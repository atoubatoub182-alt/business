"""BackgroundMonitor — honest observability (no vanity dashboards).

Aggregates task/queue/worker/workflow/scheduler/reliability metrics
from bounded SQL queries plus in-process counters.  Health is derived
from real signals (pending age, dead letters, failed workers) with
documented thresholds — never "green because everything is quiet".
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from omar_core.health import HealthStatus
from omar_core.module import ModuleHealth

from .models import epoch_of, utcnow_iso
from .store import BackgroundStore
from .types import TaskStatus


@dataclass
class Metrics:
    started_at: float = field(default_factory=time.time)
    enqueued: int = 0
    completed: int = 0
    failed: int = 0
    retried: int = 0
    cancelled: int = 0
    timed_out: int = 0
    dead_lettered: int = 0
    interrupted: int = 0
    recovery_runs: int = 0
    outbox_delivered: int = 0
    outbox_dead: int = 0
    admission_rejected: int = 0
    lease_expiries: int = 0
    stale_writes_rejected: int = 0
    completion_times_ms: deque = field(
        default_factory=lambda: deque(maxlen=200))
    last_error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        times = list(self.completion_times_ms)
        avg = (sum(times) / len(times)) if times else 0.0
        uptime = time.time() - self.started_at
        throughput = (self.completed / uptime) if uptime > 0 else 0.0
        return {
            "uptime_seconds": round(uptime, 3),
            "enqueued": self.enqueued, "completed": self.completed,
            "failed": self.failed, "retried": self.retried,
            "cancelled": self.cancelled, "timed_out": self.timed_out,
            "dead_lettered": self.dead_lettered,
            "interrupted": self.interrupted,
            "recovery_runs": self.recovery_runs,
            "outbox_delivered": self.outbox_delivered,
            "outbox_dead": self.outbox_dead,
            "admission_rejected": self.admission_rejected,
            "lease_expiries": self.lease_expiries,
            "stale_writes_rejected": self.stale_writes_rejected,
            "avg_completion_ms": round(avg, 2),
            "throughput_per_second": round(throughput, 4),
            "last_error": self.last_error,
        }


class BackgroundMonitor:
    def __init__(self, store: BackgroundStore, *,
                 workers: Any | None = None,
                 queues: Any | None = None,
                 scheduler: Any | None = None,
                 workflows: Any | None = None,
                 outbox: Any | None = None,
                 recovery: Any | None = None,
                 max_pending_age_seconds: float = 300.0,
                 max_dead_letters: int = 100) -> None:
        self._store = store
        self._workers = workers
        self._queues = queues
        self._scheduler = scheduler
        self._workflows = workflows
        self._outbox = outbox
        self._recovery = recovery
        self._max_pending_age = float(max_pending_age_seconds)
        self._max_dlq = int(max_dead_letters)
        self.metrics = Metrics()
        self._event_log: deque = deque(maxlen=500)

    # -- event hooks -------------------------------------------------------
    def on_event(self, event: str, payload: Mapping[str, Any]) -> None:
        m = self.metrics
        if event == "background.task_enqueued":
            m.enqueued += 1
            self.metrics.admission_rejected += int(
                payload.get("admission_rejected") or 0)
        elif event == "background.task_succeeded":
            m.completed += 1
            ms = payload.get("duration_ms")
            if isinstance(ms, (int, float)):
                m.completion_times_ms.append(int(ms))
        elif event == "background.task_failed":
            m.failed += 1
            m.last_error = str(payload.get("error") or "")[:300] or None
        elif event == "background.task_retry_scheduled":
            m.retried += 1
        elif event == "background.task_cancelled":
            m.cancelled += 1
        elif event == "background.task_dead_lettered":
            m.dead_lettered += 1
        elif event == "background.recovery_completed":
            m.recovery_runs += 1
        elif event == "background.outbox_dead_lettered":
            m.outbox_dead += 1
        elif event == "background.stale_write_rejected":
            m.stale_writes_rejected += 1
        elif event == "background.lease_expired":
            m.lease_expiries += 1
        elif event in ("background.task_timed_out",):
            m.timed_out += 1
        self._event_log.append({"at": utcnow_iso(), "event": event,
                                "detail": dict(payload)})

    # -- snapshot ----------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        counts = self._store.counts_by_status()
        queues = (self._queues.list_queue_statuses()
                  if self._queues is not None else [])
        workers = (self._workers.status()
                   if self._workers is not None else {})
        sched = (self._scheduler.status()
                 if self._scheduler is not None else {})
        wfs = (self._workflows.status()
               if self._workflows is not None else {})
        outbox = (self._outbox.status()
                  if self._outbox is not None else {})
        # oldest queued age
        oldest = 0
        try:
            rows = self._store._query(
                "SELECT MIN(created_epoch) AS e FROM bg_tasks "
                "WHERE namespace=? AND status=?",
                [self._store._ns, TaskStatus.QUEUED.value])
            if rows and rows[0].get("e"):
                oldest = max(0, int(time.time()) - int(rows[0]["e"]))
        except Exception:  # noqa: BLE001
            oldest = 0
        dlq = len(self._store.list_dead_letters(limit=500))
        return {
            "at": utcnow_iso(),
            "tasks": {"by_status": counts,
                      "total": sum(counts.values()),
                      "oldest_queued_seconds": oldest},
            "queues": queues,
            "workers": workers,
            "scheduler": sched,
            "workflows": wfs,
            "outbox": outbox,
            "reliability": {
                "dead_letters": dlq,
                "metrics": self.metrics.as_dict(),
            },
            "recent_events": list(self._event_log)[-20:],
        }

    # -- health ------------------------------------------------------------
    def health(self) -> ModuleHealth:
        snap = self.snapshot()
        checks: list[dict[str, Any]] = []
        healthy = True
        degraded = False

        # 1) queues not backed up beyond age threshold
        age = snap["tasks"]["oldest_queued_seconds"]
        q_ok = age <= self._max_pending_age
        healthy = healthy and q_ok
        degraded = degraded or (not q_ok and age <=
                                self._max_pending_age * 4)
        checks.append({"name": "queue_backlog", "healthy": q_ok,
                       "detail": {"oldest_queued_seconds": age,
                                  "threshold":
                                      self._max_pending_age}})

        # 2) dead letters within tolerance
        dlq = snap["reliability"]["dead_letters"]
        dlq_ok = dlq <= self._max_dlq
        healthy = healthy and dlq_ok
        degraded = degraded or not dlq_ok
        checks.append({"name": "dead_letters", "healthy": dlq_ok,
                       "detail": {"count": dlq,
                                  "threshold": self._max_dlq}})

        # 3) workers alive when expected
        w = snap["workers"]
        configured = int(w.get("configured", w.get("workers", 0)) or 0)
        w_ok = (not w) or w.get("threads_alive", 0) > 0 or \
            configured == 0 or \
            (not w.get("started") and w.get("workers", 0) == 0)
        if w.get("started") and configured > 0 and \
                w.get("threads_alive", 0) == 0:
            w_ok = False
        healthy = healthy and w_ok
        checks.append({"name": "workers", "healthy": w_ok,
                       "detail": {"started": w.get("started"),
                                  "threads_alive":
                                      w.get("threads_alive"),
                                  "paused": w.get("paused")}})

        # 4) emergency pause is a degraded signal (intentional)
        if w.get("paused"):
            degraded = True
            checks.append({"name": "emergency_pause",
                           "healthy": False,
                           "detail": {"paused": True}})

        # 5) outbox backlog
        pending_ob = int(snap["outbox"].get("pending") or 0)
        ob_ok = pending_ob <= 1000
        healthy = healthy and ob_ok
        checks.append({"name": "outbox_backlog", "healthy": ob_ok,
                       "detail": {"pending": pending_ob,
                                  "threshold": 1000}})

        # 6) scheduler errors
        sched_states = snap["scheduler"].get("by_state", {})
        err_count = int(sched_states.get("error", 0))
        s_ok = err_count == 0
        healthy = healthy and s_ok
        checks.append({"name": "schedules", "healthy": s_ok,
                       "detail": {"by_state": sched_states}})

        problems = [c["name"] for c in checks if not c["healthy"]]
        if not healthy:
            status = HealthStatus.FAILED
        elif degraded:
            status = HealthStatus.DEGRADED
        else:
            status = HealthStatus.OK
        return ModuleHealth(
            status=status,
            message=("background engine healthy" if status is
                     HealthStatus.OK else
                     f"issues: {', '.join(problems)}"),
            details={"checks": checks,
                     "tasks_total": snap["tasks"]["total"],
                     "oldest_queued_seconds": age})

    def recent_events(self, *, event: str | None = None,
                      limit: int = 50) -> list[dict[str, Any]]:
        items = list(self._event_log)[-limit:]
        if event:
            items = [e for e in items if e["event"] == event]
        return list(reversed(items))
