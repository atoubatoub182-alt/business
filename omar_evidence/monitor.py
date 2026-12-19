"""Evidence & truth observability: bounded counters and snapshots."""

from __future__ import annotations

import threading
from collections import deque
from datetime import datetime
from typing import Any, Callable

from .models import now_utc

__all__ = ["EvidenceMonitor"]


class EvidenceMonitor:
    """Thread-safe counters + bounded job/verification history.

    Snapshots contain counts/statuses only — no payload bodies, no
    secrets (test-enforced).
    """

    def __init__(
        self,
        *,
        history: int = 200,
        latency_samples: int = 512,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}
        self._by_status: dict[str, int] = {}
        self._by_conflict_state: dict[str, int] = {}
        self._by_category: dict[str, int] = {}
        self._history: deque[dict[str, Any]] = deque(maxlen=history)
        self._latency: deque[float] = deque(maxlen=latency_samples)
        self._clock = clock

    # -- recording ---------------------------------------------------------
    def incr(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + amount

    def record_verification(self, *, claim_id: str, status: str,
                            duration_ms: float) -> None:
        with self._lock:
            self._counters["verifications"] = \
                self._counters.get("verifications", 0) + 1
            self._by_status[status] = self._by_status.get(status, 0) + 1
            self._latency.append(float(duration_ms))
            self._history.append({
                "kind": "verification",
                "claim_id": claim_id,
                "status": status,
                "duration_ms": round(float(duration_ms), 3),
                "at": self._clock().isoformat(),
            })

    def record_evidence(self, *, evidence_id: str, origin: str) -> None:
        with self._lock:
            self._counters["evidence_recorded"] = \
                self._counters.get("evidence_recorded", 0) + 1
            key = f"origin.{origin}"
            self._counters[key] = self._counters.get(key, 0) + 1

    def record_claim(self, *, category: str, created: bool) -> None:
        with self._lock:
            key = "claims_created" if created else "claims_reused"
            self._counters[key] = self._counters.get(key, 0) + 1
            self._by_category[category] = \
                self._by_category.get(category, 0) + 1

    def record_conflict(self, *, state: str) -> None:
        with self._lock:
            self._counters["conflicts_recorded"] = \
                self._counters.get("conflicts_recorded", 0) + 1
            self._by_conflict_state[state] = \
                self._by_conflict_state.get(state, 0) + 1

    def record_event_failure(self, topic: str) -> None:
        with self._lock:
            self._counters["event_failures"] = \
                self._counters.get("event_failures", 0) + 1

    # -- reads -------------------------------------------------------------
    def _percentile(self, pct: float) -> float | None:
        if not self._latency:
            return None
        data = sorted(self._latency)
        idx = min(len(data) - 1, max(0, int(round(pct * (len(data) - 1)))))
        return round(data[idx], 3)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "counters": dict(self._counters),
                "verifications_by_status": dict(self._by_status),
                "conflicts_by_state": dict(self._by_conflict_state),
                "claims_by_category": dict(self._by_category),
                "latency_p50_ms": self._percentile(0.5),
                "latency_p95_ms": self._percentile(0.95),
                "history_size": len(self._history),
                "history": [
                    dict(h) for h in list(self._history)[-50:]],
            }
