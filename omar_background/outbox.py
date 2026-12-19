"""Transactional outbox — durable bridge to the in-memory EventBus.

State changes and their events are committed together (outbox row in
the same transaction as the change); a dispatcher thread later
publishes to :class:`omar_core.events.EventBus` with retries, acks,
duplicate suppression and bounded batches.  This is what turns the
in-memory bus into at-least-once delivery with observable receipts.
"""

from __future__ import annotations

import fnmatch
import threading
import time
from typing import Any, Callable, Mapping

from .errors import OutboxError
from .models import (
    DeadLetter,
    OutboxRecord,
    epoch_of,
    new_id,
    utcnow_iso,
)
from .store import BackgroundStore
from .types import OutboxStatus, Priority, RetryPolicy


class OutboxManager:
    def __init__(
        self,
        store: BackgroundStore,
        *,
        bus: Any | None = None,
        batch_size: int = 50,
        poll_seconds: float = 0.1,
        max_attempts: int = 5,
        backoff_base: float = 0.5,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._bus = bus
        self._batch = int(batch_size)
        self._poll = float(poll_seconds)
        self._max_attempts = int(max_attempts)
        self._backoff = float(backoff_base)
        self._emit = emit or (lambda t, p: None)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._delivered = 0
        self._failed = 0
        self._dead = 0
        self._dedup: dict[str, float] = {}   # delivery key → epoch
        self._lock = threading.Lock()

    # -- publishing (producer side, same-tx as state change) ---------------
    def publish(self, topic: str, payload: Mapping[str, Any], *,
                source: str = "background",
                correlation_id: str | None = None) -> str:
        """Persist an event for durable delivery (never lost)."""
        if self._bus is None and not self._allow_busless():
            raise OutboxError("no event bus bound to outbox")
        rec = OutboxRecord.create(
            topic, payload, source=source,
            correlation_id=correlation_id,
            max_attempts=self._max_attempts)
        self._store.enqueue_outbox({
            "outbox_id": rec.outbox_id, "topic": rec.topic,
            "payload_json": __import__("json").dumps(
                dict(rec.payload), sort_keys=True, default=str),
            "source": rec.source,
            "status": rec.status.value, "attempts": 0,
            "max_attempts": rec.max_attempts,
            "next_attempt_at": rec.next_attempt_at,
            "next_attempt_epoch": epoch_of(rec.next_attempt_at),
            "created_at": rec.created_at, "delivered_at": None,
            "last_error": None, "correlation_id": rec.correlation_id,
            "version": 1})
        return rec.outbox_id

    def _allow_busless(self) -> bool:
        # unit tests may exercise persistence without a bus; real
        # engines always bind one in module._build()
        return getattr(self, "_busless_ok", False)

    def allow_busless(self) -> None:
        self._busless_ok = True

    # -- dispatcher --------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop,
                                        name="bg-outbox",
                                        daemon=True)
        self._thread.start()

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.drain_once()
            except Exception as exc:  # noqa: BLE001 — isolate
                self._emit("background.outbox_error", {
                    "schema": "background.v1",
                    "error": str(exc)[:300]})
            self._stop.wait(self._poll)

    def drain_once(self) -> int:
        """Deliver one bounded batch; returns delivered count."""
        now = int(time.time())
        rows = self._store.due_outbox(now, limit=self._batch)
        delivered = 0
        for row in rows:
            outbox_id = row["outbox_id"]
            topic = row["topic"]
            import json
            payload = json.loads(row.get("payload_json") or "{}")
            attempts = int(row.get("attempts") or 0)
            # claim: pending → in-flight marker via status pending only
            if row.get("status") not in ("pending", "failed"):
                continue
            try:
                if self._bus is None:
                    raise OutboxError("no event bus bound")
                # duplicate suppression window (at-least-once
                # semantics): only a SUCCESSFUL publish records the
                # key — failures must never look "delivered"
                key = f"{outbox_id}:{topic}"
                with self._lock:
                    seen_at = self._dedup.get(key)
                    if seen_at is not None and now - seen_at < 2:
                        # recently delivered — suppress re-publish
                        self._store.update_outbox(outbox_id, {
                            "status": OutboxStatus.DELIVERED.value,
                            "delivered_at": utcnow_iso(),
                            "last_error": None})
                        delivered += 1
                        continue
                self._bus.publish(topic, payload)
                with self._lock:
                    self._dedup[key] = now
                self._store.update_outbox(outbox_id, {
                    "status": OutboxStatus.DELIVERED.value,
                    "attempts": attempts + 1,
                    "delivered_at": utcnow_iso(),
                    "last_error": None})
                self._store.add_outbox_attempt(
                    outbox_id, attempts + 1, "delivered", None)
                delivered += 1
                self._delivered += 1
            except Exception as exc:  # noqa: BLE001
                self._failed += 1
                err = f"{type(exc).__name__}: {exc}"[:300]
                new_attempts = attempts + 1
                if new_attempts >= int(row.get("max_attempts")
                                       or self._max_attempts):
                    self._store.update_outbox(outbox_id, {
                        "status": OutboxStatus.DEAD_LETTERED.value,
                        "attempts": new_attempts,
                        "last_error": err})
                    self._store.add_outbox_attempt(
                        outbox_id, new_attempts, "dead_lettered", err)
                    dl = DeadLetter.create(
                        "outbox", outbox_id,
                        "outbox delivery exhausted",
                        "transient", payload={"topic": topic,
                                              "error": err})
                    self._store.add_dead_letter({
                        "dlq_id": dl.dlq_id,
                        "object_type": dl.object_type,
                        "object_id": dl.object_id,
                        "reason": dl.reason,
                        "error_category": dl.error_category,
                        "payload_json": __import__("json").dumps(
                            dict(dl.payload), sort_keys=True),
                        "created_at": dl.created_at, "retried": 0,
                        "version": 1})
                    self._dead += 1
                    self._emit("background.outbox_dead_lettered", {
                        "schema": "background.v1",
                        "outbox_id": outbox_id, "topic": topic})
                else:
                    delay = min(60.0, self._backoff *
                                (2 ** (new_attempts - 1)))
                    import datetime as _dt
                    nxt = (_dt.datetime.now(_dt.timezone.utc)
                           + _dt.timedelta(seconds=delay)).isoformat(
                               timespec="seconds")
                    self._store.update_outbox(outbox_id, {
                        "status": OutboxStatus.FAILED.value,
                        "attempts": new_attempts,
                        "next_attempt_at": nxt,
                        "next_attempt_epoch": epoch_of(nxt),
                        "last_error": err})
                    self._store.add_outbox_attempt(
                        outbox_id, new_attempts, "failed", err)
        # bound the dedup table
        with self._lock:
            if len(self._dedup) > 5000:
                cutoff = now - 60
                self._dedup = {k: v for k, v in self._dedup.items()
                               if v >= cutoff}
        return delivered

    def replay(self, *, outbox_id: str | None = None,
               topic: str | None = None, limit: int = 20
               ) -> dict[str, Any]:
        """Manual replay of dead-lettered/failed events (bounded)."""
        if outbox_id is not None:
            row = self._store.get_outbox(outbox_id)
            rows = [row] if row else []
        else:
            rows = (self._store.list_outbox(
                status=OutboxStatus.DEAD_LETTERED.value, limit=limit)
                + self._store.list_outbox(
                    status=OutboxStatus.FAILED.value, limit=limit))
        replayed = 0
        for r in rows[:limit]:
            if r is None:
                continue
            if topic and r["topic"] != topic:
                continue
            self._store.update_outbox(r["outbox_id"], {
                "status": OutboxStatus.PENDING.value,
                "attempts": 0, "next_attempt_at": utcnow_iso(),
                "next_attempt_epoch": int(time.time()),
                "last_error": None})
            replayed += 1
            self._emit("background.outbox_replayed", {
                "schema": "background.v1",
                "outbox_id": r["outbox_id"], "topic": r["topic"]})
        return {"replayed": replayed}

    # -- inspection --------------------------------------------------------
    def pending_count(self) -> int:
        return len(self._store.due_outbox(int(time.time()), limit=1000))

    def status(self) -> dict[str, Any]:
        return {
            "delivered": self._delivered, "failed": self._failed,
            "dead": self._dead,
            "pending": self.pending_count(),
            "running": self._thread is not None
            and self._thread.is_alive(),
            "batch_size": self._batch,
        }

    def stats(self) -> dict[str, Any]:
        return self.status()
