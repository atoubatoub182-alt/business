"""Scheduler — durable one-time and recurring execution plans.

Time semantics: ``next_run_at`` is persisted (survives restarts),
computed in the schedule's timezone (IANA names), and evaluated
against a real clock.  Missed runs are resolved by an explicit
:class:`~omar_background.types.MissedRunPolicy` — never silently
duplicated, never silently dropped.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import ScheduleError, ScheduleNotFoundError
from .models import BackgroundTask, ScheduleDef, epoch_of, new_id, utcnow_iso
from .store import BackgroundStore
from .types import (
    MissedRunPolicy,
    Priority,
    ScheduleKind,
    ScheduleState,
    TaskStatus,
    check_transition,
)

UTC = timezone.utc


def _tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ScheduleError(
            f"unknown timezone {name!r}",
            context={"timezone": name}) from exc


def compute_next_run(
    kind: ScheduleKind | str,
    *,
    after: datetime,
    timezone_name: str = "UTC",
    interval_seconds: int | None = None,
    hour: int | None = None,
    minute: int = 0,
    weekday: int | None = None,
) -> datetime:
    """Next fire time strictly after ``after`` (aware datetime)."""
    k = kind if isinstance(kind, ScheduleKind) else ScheduleKind(str(kind))
    tz = _tz(timezone_name)
    local = after.astimezone(tz)

    if k is ScheduleKind.ONE_TIME:
        raise ScheduleError("one_time schedule has no next run")
    if k is ScheduleKind.INTERVAL:
        if not interval_seconds or interval_seconds < 1:
            raise ScheduleError("interval schedule requires "
                                "interval_seconds >= 1")
        base = local.replace(second=0, microsecond=0)
        step = timedelta(seconds=interval_seconds)
        nxt = base + step
        while nxt <= local:
            nxt += step
        return nxt
    if k is ScheduleKind.HOURLY:
        cand = local.replace(minute=minute, second=0, microsecond=0)
        if cand <= local:
            cand += timedelta(hours=1)
        return cand
    if k is ScheduleKind.DAILY:
        h = 0 if hour is None else int(hour)
        if not 0 <= h <= 23 or not 0 <= int(minute) <= 59:
            raise ScheduleError("hour/minute out of range",
                                context={"hour": h, "minute": minute})
        cand = local.replace(hour=h, minute=int(minute), second=0,
                             microsecond=0)
        if cand <= local:
            cand += timedelta(days=1)
        return cand
    if k is ScheduleKind.WEEKLY:
        h = 0 if hour is None else int(hour)
        if weekday is None or not 0 <= int(weekday) <= 6:
            raise ScheduleError("weekly schedule requires weekday 0..6 "
                                "(0=Monday)")
        cand = local.replace(hour=h, minute=int(minute), second=0,
                             microsecond=0)
        cand = cand + timedelta(
            days=(int(weekday) - cand.weekday()) % 7)
        if cand <= local:
            cand += timedelta(days=7)
        return cand
    raise ScheduleError(f"unsupported schedule kind {k!r}")


class Scheduler:
    def __init__(
        self,
        store: BackgroundStore,
        *,
        enqueue: Callable[..., Any],
        default_policy: MissedRunPolicy = MissedRunPolicy.SKIP,
        max_catchup: int = 5,
        tick_seconds: float = 0.1,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._enqueue = enqueue
        self._default_policy = default_policy
        self._max_catchup = int(max_catchup)
        self._tick = float(tick_seconds)
        self._emit = emit or (lambda t, p: None)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._fired_total = 0
        self._skipped_total = 0
        self._lock = threading.RLock()

    # -- schedule management ---------------------------------------------
    def create(
        self,
        name: str,
        task_type: str,
        kind: ScheduleKind | str,
        *,
        schedule_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        queue_id: str = "default",
        priority: Priority | int | str = Priority.NORMAL,
        interval_seconds: int | None = None,
        hour: int | None = None,
        minute: int = 0,
        weekday: int | None = None,
        timezone_name: str = "UTC",
        start_at: str | datetime | None = None,
        missed_policy: MissedRunPolicy | str | None = None,
        max_concurrent: int = 1,
        max_catchup: int | None = None,
    ) -> ScheduleDef:
        k = kind if isinstance(kind, ScheduleKind) else ScheduleKind(
            str(kind))
        tz = _tz(timezone_name)
        policy = (self._default_policy if missed_policy is None
                  else (missed_policy if isinstance(missed_policy,
                                                    MissedRunPolicy)
                        else MissedRunPolicy(str(missed_policy))))
        now = datetime.now(UTC)
        if start_at is not None:
            first = (start_at if isinstance(start_at, datetime)
                     else datetime.fromisoformat(
                         str(start_at).replace("Z", "+00:00")))
            if first.tzinfo is None:
                first = first.replace(tzinfo=UTC)
        else:
            try:
                first = compute_next_run(
                    k, after=now, timezone_name=timezone_name,
                    interval_seconds=interval_seconds, hour=hour,
                    minute=minute, weekday=weekday)
            except ScheduleError:
                if k is ScheduleKind.ONE_TIME:
                    raise ScheduleError(
                        "one_time schedule requires start_at")
                raise
        if k is ScheduleKind.ONE_TIME:
            next_run = first
        else:
            next_run = first if first > now else compute_next_run(
                k, after=now, timezone_name=timezone_name,
                interval_seconds=interval_seconds, hour=hour,
                minute=minute, weekday=weekday)

        sid = schedule_id or new_id("sch")
        if self._store.get_schedule_row(sid) is not None:
            raise ScheduleError(
                f"schedule id already exists: {sid}",
                context={"schedule_id": sid})
        row = {
            "schedule_id": sid, "name": str(name)[:200],
            "task_type": task_type, "kind": k.value,
            "state": ScheduleState.ENABLED.value,
            "payload_json": __import__("json").dumps(
                dict(payload or {}), sort_keys=True, default=str),
            "queue_id": queue_id,
            "priority": int(Priority.coerce(priority)),
            "interval_seconds": interval_seconds,
            "hour": hour, "minute": int(minute), "weekday": weekday,
            "timezone_name": timezone_name,
            "next_run_at": next_run.astimezone(UTC).isoformat(
                timespec="seconds"),
            "next_run_epoch": int(next_run.timestamp()),
            "last_run_at": None, "last_status": None,
            "missed_policy": policy.value,
            "max_concurrent": int(max_concurrent),
            "max_catchup": int(max_catchup or self._max_catchup),
            "catchup_count": 0,
            "created_at": utcnow_iso(), "updated_at": utcnow_iso(),
            "version": 1,
        }
        self._store.upsert_schedule(row)
        self._store.add_audit("schedule.created", object_type="schedule",
                              object_id=sid, detail={
                                  "task_type": task_type,
                                  "kind": k.value,
                                  "timezone": timezone_name})
        self._emit("background.schedule_created", {
            "schema": "background.v1", "schedule_id": sid,
            "task_type": task_type, "kind": k.value})
        return self._def_from_row(
            self._store.get_schedule_row(sid) or row)

    @staticmethod
    def _def_from_row(row: Mapping[str, Any]) -> ScheduleDef:
        import json
        return ScheduleDef(
            schedule_id=row["schedule_id"], name=row["name"],
            task_type=row["task_type"],
            kind=ScheduleKind(row["kind"]),
            state=ScheduleState(row["state"]),
            payload=json.loads(row.get("payload_json") or "{}"),
            queue_id=row["queue_id"],
            priority=Priority.coerce(row["priority"]),
            interval_seconds=row.get("interval_seconds"),
            hour=row.get("hour"), minute=int(row.get("minute") or 0),
            weekday=row.get("weekday"),
            timezone_name=row.get("timezone_name") or "UTC",
            next_run_at=row.get("next_run_at"),
            last_run_at=row.get("last_run_at"),
            last_status=row.get("last_status"),
            missed_policy=MissedRunPolicy(row.get("missed_policy")
                                          or "skip"),
            max_concurrent=int(row.get("max_concurrent") or 1),
            max_catchup=int(row.get("max_catchup") or 5),
            catchup_count=int(row.get("catchup_count") or 0),
            created_at=row.get("created_at") or utcnow_iso(),
            updated_at=row.get("updated_at") or utcnow_iso(),
            version=int(row.get("version", 1)))

    def get(self, schedule_id: str) -> ScheduleDef:
        row = self._store.get_schedule_row(schedule_id)
        if row is None:
            raise ScheduleNotFoundError(
                f"schedule not found: {schedule_id}")
        return self._def_from_row(row)

    def list(self, *, limit: int = 100) -> list[ScheduleDef]:
        return [self._def_from_row(r)
                for r in self._store.list_schedule_rows()[:limit]]

    def pause(self, schedule_id: str) -> ScheduleDef:
        return self._set_state(schedule_id, ScheduleState.PAUSED)

    def resume(self, schedule_id: str) -> ScheduleDef:
        row = self._require(schedule_id)
        # recompute next run from now (the paused window is missed)
        sdef = self._def_from_row(row)
        return self._reschedule(sdef, after=datetime.now(UTC),
                                state=ScheduleState.ENABLED)

    def remove(self, schedule_id: str) -> bool:
        row = self._store.get_schedule_row(schedule_id)
        if row is None:
            return False
        self._store.add_audit("schedule.removed",
                              object_type="schedule",
                              object_id=schedule_id)
        # soft-disable: mark disabled (rows retained for audit)
        self._store.upsert_schedule({
            **{k: v for k, v in row.items()
               if k not in ("namespace", "version")},
            "state": ScheduleState.DISABLED.value,
            "updated_at": utcnow_iso()})
        self._emit("background.schedule_removed", {
            "schema": "background.v1", "schedule_id": schedule_id})
        return True

    def _require(self, schedule_id: str) -> dict[str, Any]:
        row = self._store.get_schedule_row(schedule_id)
        if row is None:
            raise ScheduleNotFoundError(
                f"schedule not found: {schedule_id}")
        return row

    def _set_state(self, schedule_id: str,
                   state: ScheduleState) -> ScheduleDef:
        row = self._require(schedule_id)
        self._store.upsert_schedule({
            **{k: v for k, v in row.items()
               if k not in ("namespace", "version")},
            "state": state.value, "updated_at": utcnow_iso()})
        return self._def_from_row(self._require(schedule_id))

    def _reschedule(self, sdef: ScheduleDef, *, after: datetime,
                    state: ScheduleState | None = None
                    ) -> ScheduleDef:
        if sdef.kind is ScheduleKind.ONE_TIME:
            next_run_at = None
            next_epoch = None
        else:
            nxt = compute_next_run(
                sdef.kind, after=after,
                timezone_name=sdef.timezone_name,
                interval_seconds=sdef.interval_seconds,
                hour=sdef.hour, minute=sdef.minute,
                weekday=sdef.weekday)
            next_run_at = nxt.astimezone(UTC).isoformat(
                timespec="seconds")
            next_epoch = int(nxt.timestamp())
        row = self._require(sdef.schedule_id)
        self._store.upsert_schedule({
            **{k: v for k, v in row.items()
               if k not in ("namespace", "version")},
            "next_run_at": next_run_at,
            "next_run_epoch": next_epoch,
            "state": (state.value if state is not None
                      else row["state"]),
            "updated_at": utcnow_iso()})
        return self._def_from_row(self._require(sdef.schedule_id))

    # -- firing ------------------------------------------------------------
    def tick(self, now_epoch_int: int | None = None) -> int:
        """Promote due retries + fire due schedules."""
        now = now_epoch_int if now_epoch_int is not None else int(
            datetime.now(UTC).timestamp())
        fired = self.promote_retries(now)
        for row in self._store.due_schedules(now):
            with self._lock:
                try:
                    fired += self._fire_one(row, now)
                except Exception as exc:  # noqa: BLE001 — isolate
                    self._store.upsert_schedule({
                        **{k: v for k, v in row.items()
                           if k not in ("namespace", "version")},
                        "state": ScheduleState.ERROR.value,
                        "last_status": f"error: {exc}"[:200],
                        "updated_at": utcnow_iso()})
                    self._emit("background.schedule_error", {
                        "schema": "background.v1",
                        "schedule_id": row["schedule_id"],
                        "error": str(exc)[:300]})
        return fired

    def _fire_one(self, row: Mapping[str, Any], now: int) -> int:
        sid = row["schedule_id"]
        sdef = self._def_from_row(row)
        planned_epoch = int(row.get("next_run_epoch") or 0)
        planned_iso = row.get("next_run_at") or utcnow_iso()

        # overlap prevention: bound concurrent runs
        if self._store.active_schedule_runs(sid) >= sdef.max_concurrent:
            self._skipped_total += 1
            run = {"run_id": new_id("run"), "schedule_id": sid,
                   "planned_at": planned_iso,
                   "planned_epoch": planned_epoch,
                   "fired_at": utcnow_iso(), "status": "skipped",
                   "task_id": None,
                   "note": "overlap: concurrent run in flight",
                   "version": 1}
            self._store.add_schedule_run(run)
            self._reschedule(sdef, after=datetime.now(UTC))
            self._emit("background.schedule_skipped", {
                "schema": "background.v1", "schedule_id": sid,
                "reason": "overlap"})
            return 0

        # missed runs (delayed tick / restart)
        overdue = now - planned_epoch
        interval = int(sdef.interval_seconds or 0)
        missed = 0
        if overdue > max(60, interval or 60) and \
                sdef.kind is not ScheduleKind.ONE_TIME:
            missed = max(1, overdue // interval) if interval else 1

        if missed and sdef.missed_policy is MissedRunPolicy.SKIP:
            self._skipped_total += 1
            self._store.add_schedule_run({
                "run_id": new_id("run"), "schedule_id": sid,
                "planned_at": planned_iso,
                "planned_epoch": planned_epoch,
                "fired_at": utcnow_iso(), "status": "skipped",
                "task_id": None,
                "note": f"missed_policy=skip ({missed} missed)",
                "version": 1})
            self._reschedule(sdef, after=datetime.now(UTC))
            self._emit("background.schedule_skipped", {
                "schema": "background.v1", "schedule_id": sid,
                "reason": "missed_skip", "missed": missed})
            return 0

        if missed and sdef.missed_policy is MissedRunPolicy.REJECT:
            self._store.add_schedule_run({
                "run_id": new_id("run"), "schedule_id": sid,
                "planned_at": planned_iso,
                "planned_epoch": planned_epoch,
                "fired_at": utcnow_iso(), "status": "rejected",
                "task_id": None,
                "note": "missed_policy=reject — schedule marked error",
                "version": 1})
            self._store.upsert_schedule({
                **{k: v for k, v in row.items()
                   if k not in ("namespace", "version")},
                "state": ScheduleState.ERROR.value,
                "last_status": "rejected: missed window",
                "updated_at": utcnow_iso()})
            self._emit("background.schedule_rejected", {
                "schema": "background.v1", "schedule_id": sid})
            return 0

        enqueued = 0
        runs_to_fire: list[str] = []
        if missed and sdef.missed_policy is MissedRunPolicy.RUN_ONCE:
            runs_to_fire = [planned_iso]
        elif missed and sdef.missed_policy is \
                MissedRunPolicy.CATCH_UP_BOUNDED:
            count = min(missed, sdef.max_catchup,
                        self._max_catchup)
            base = datetime.fromisoformat(planned_iso)
            interval_dt = timedelta(
                seconds=interval or max(60, overdue // max(1, missed)))
            for i in range(count):
                runs_to_fire.append(
                    (base + interval_dt * i).astimezone(UTC).isoformat(
                        timespec="seconds"))
        else:
            runs_to_fire = [planned_iso]

        for planned in runs_to_fire:
            idem = f"sched:{sid}:{planned}"
            res = self._enqueue(
                sdef.task_type, dict(sdef.payload),
                queue_id=sdef.queue_id, priority=sdef.priority,
                idempotency_key=idem, schedule_id=sid,
                execution_metadata={"schedule_id": sid,
                                    "planned_at": planned})
            if res.admitted:
                enqueued += 1
                self._fired_total += 1
                self._store.add_schedule_run({
                    "run_id": new_id("run"), "schedule_id": sid,
                    "planned_at": planned,
                    "planned_epoch": epoch_of(planned),
                    "fired_at": utcnow_iso(), "status": "enqueued",
                    "task_id": res.task_id, "note": "",
                    "version": 1})
                self._emit("background.schedule_fired", {
                    "schema": "background.v1", "schedule_id": sid,
                    "task_id": res.task_id, "planned_at": planned})

        self._store.upsert_schedule({
            **{k: v for k, v in row.items()
               if k not in ("namespace", "version")},
            "last_run_at": utcnow_iso(),
            "last_status": ("enqueued" if enqueued else
                            f"admission:{res.code if runs_to_fire else 'n/a'}")
            if runs_to_fire else "no_run",
            "updated_at": utcnow_iso()})
        self._reschedule(sdef, after=datetime.now(UTC))
        return enqueued

    def promote_retries(self, now_epoch_int: int) -> int:
        """RETRY_WAIT → QUEUED when the backoff window elapsed."""
        promoted = 0
        for row in self._store.due_retry_wait(now_epoch_int):
            try:
                self._store.transition(
                    row["task_id"], TaskStatus.QUEUED,
                    actor="scheduler",
                    reason="retry backoff elapsed",
                    expected=[TaskStatus.RETRY_WAIT],
                    fields={"next_retry_at": None,
                            "next_retry_epoch": None})
                promoted += 1
                self._emit("background.task_requeued", {
                    "schema": "background.v1",
                    "task_id": row["task_id"]})
            except Exception:  # noqa: BLE001 — isolate
                continue
        if promoted and self._workers_notify is not None:
            try:
                self._workers_notify()
            except Exception:  # noqa: BLE001
                pass
        return promoted

    #: set by the module so promoted retries wake idle workers
    _workers_notify: Any = None

    def set_notify(self, fn: Any) -> None:
        self._workers_notify = fn

    # -- recovery ----------------------------------------------------------
    def recover(self) -> dict[str, Any]:
        """Reconcile persisted schedules after a restart."""
        now = datetime.now(UTC)
        stats = {"checked": 0, "rescheduled": 0, "errors": 0,
                 "misfires_resolved": 0}
        for row in self._store.list_schedule_rows():
            stats["checked"] += 1
            try:
                sdef = self._def_from_row(row)
                if sdef.state is not ScheduleState.ENABLED:
                    continue
                nxt_epoch = int(row.get("next_run_epoch") or 0)
                if sdef.kind is ScheduleKind.ONE_TIME:
                    if nxt_epoch and nxt_epoch <= int(now.timestamp()):
                        # due → let tick fire it; nothing to fix
                        pass
                    continue
                if not row.get("next_run_at") or (
                        nxt_epoch and nxt_epoch <= 0):
                    self._reschedule(sdef, after=now)
                    stats["rescheduled"] += 1
                    continue
                # compute the true next from now if stale (e.g. long
                # downtime) — catch-up handled by missed policy at fire
                nxt = compute_next_run(
                    sdef.kind, after=now,
                    timezone_name=sdef.timezone_name,
                    interval_seconds=sdef.interval_seconds,
                    hour=sdef.hour, minute=sdef.minute,
                    weekday=sdef.weekday)
                if nxt_epoch and nxt_epoch > int(now.timestamp()) + \
                        86400 * 365:
                    self._reschedule(sdef, after=now)
                    stats["rescheduled"] += 1
            except Exception as exc:  # noqa: BLE001
                stats["errors"] += 1
                self._emit("background.schedule_recover_error", {
                    "schema": "background.v1",
                    "schedule_id": row.get("schedule_id"),
                    "error": str(exc)[:200]})
        return stats

    # -- runtime -----------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="bg-scheduler", daemon=True)
        self._thread.start()

    def stop(self, *, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 — isolate
                self._emit("background.scheduler_error", {
                    "schema": "background.v1",
                    "error": str(exc)[:300]})
            self._stop.wait(self._tick)

    def status(self) -> dict[str, Any]:
        rows = self._store.list_schedule_rows()
        by_state: dict[str, int] = {}
        for r in rows:
            by_state[r["state"]] = by_state.get(r["state"], 0) + 1
        return {
            "schedules": len(rows), "by_state": by_state,
            "fired_total": self._fired_total,
            "skipped_total": self._skipped_total,
            "running": self._thread is not None
            and self._thread.is_alive(),
        }
