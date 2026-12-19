"""Crash recovery — never assume a side effect is safe to repeat.

Recovery runs before workers start (and on demand): expired leases
are cleared, interrupted tasks are judged by their declared
:class:`~omar_background.types.SideEffect`, and every action is
recorded in a :class:`~omar_background.models.RecoveryReport`
emitted only after durable updates land.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from .models import RecoveryReport, epoch_of, utcnow_iso
from .store import BackgroundStore
from .types import SideEffect, TaskStatus

UTC = timezone.utc


class RecoveryManager:
    def __init__(
        self,
        store: BackgroundStore,
        *,
        scheduler: Any | None = None,
        workflows: Any | None = None,
        outbox: Any | None = None,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        unsafe_action: str = "dead_letter",
    ) -> None:
        self._store = store
        self._scheduler = scheduler
        self._workflows = workflows
        self._outbox = outbox
        self._emit = emit or (lambda t, p: None)
        self._unsafe = unsafe_action
        self._last_report: RecoveryReport | None = None

    def run(self) -> RecoveryReport:
        started = utcnow_iso()
        now = int(datetime.now(UTC).timestamp())
        problems: list[str] = []
        interrupted = 0
        requeued = 0
        unsafe_manual = 0
        leases_expired = 0
        promoted = 0
        workflows_recovered = 0
        schedules_recovered = 0
        outbox_pending = 0

        # 1) expired leases → interrupted (ownership lost, not silent)
        for row in self._store.expired_active_tasks(now):
            task_id = row["task_id"]
            status = row["status"]
            try:
                self._store.transition(
                    task_id, TaskStatus.INTERRUPTED, actor="recovery",
                    reason=f"lease expired while {status}",
                    expected=[status],
                    fields={"lease_token": None, "lease_owner": None,
                            "lease_expires_at": None,
                            "lease_expires_epoch": None,
                            "heartbeat_at": None})
                interrupted += 1
                leases_expired += 1
            except Exception as exc:  # noqa: BLE001
                problems.append(f"lease_expire_failed:{task_id}:"
                                f"{exc}"[:200])

        # 2) INTERRUPTED/RECOVERY_PENDING → judged by side effects
        for row in self._store.interrupted_tasks():
            task_id = row["task_id"]
            side = row.get("side_effect") or SideEffect.IDEMPOTENT.value
            attempts = int(row.get("attempt_count") or 0)
            max_attempts = int(row.get("max_attempts") or 3)
            try:
                if side == SideEffect.PURE.value or (
                        side == SideEffect.IDEMPOTENT.value
                        and attempts < max_attempts):
                    # safe to re-run: → RECOVERY_PENDING → QUEUED
                    self._store.transition(
                        task_id, TaskStatus.RECOVERY_PENDING,
                        actor="recovery",
                        reason=f"side_effect={side}: safe to re-run")
                    self._store.transition(
                        task_id, TaskStatus.QUEUED, actor="recovery",
                        reason="recovered after interruption",
                        fields={"lease_token": None,
                                "lease_owner": None,
                                "lease_expires_at": None,
                                "lease_expires_epoch": None,
                                "next_retry_at": None,
                                "next_retry_epoch": None})
                    requeued += 1
                elif side == SideEffect.AT_MOST_ONCE.value:
                    # NEVER auto-repeat side effects
                    if self._unsafe == "dead_letter":
                        self._store.transition(
                            task_id, TaskStatus.DEAD_LETTERED,
                            actor="recovery",
                            reason="at_most_once side effect after "
                                   "interrupt — manual review required",
                            expected=[TaskStatus.INTERRUPTED,
                                      TaskStatus.RECOVERY_PENDING])
                        from .models import DeadLetter
                        dl = DeadLetter.create(
                            "task", task_id,
                            "interrupted at_most_once task requires "
                            "manual review", "worker_failure",
                            payload={"task_type": row.get("task_type"),
                                     "attempt": attempts})
                        self._store.add_dead_letter({
                            "dlq_id": dl.dlq_id,
                            "object_type": dl.object_type,
                            "object_id": dl.object_id,
                            "reason": dl.reason,
                            "error_category": dl.error_category,
                            "payload_json": json.dumps(
                                dict(dl.payload), sort_keys=True),
                            "created_at": dl.created_at,
                            "retried": 0, "version": 1})
                    else:
                        self._store.transition(
                            task_id, TaskStatus.FAILED, actor="recovery",
                            reason="at_most_once interrupted — failed "
                                   "for manual review",
                            fields={"error_category":
                                    "worker_failure",
                                    "error_message":
                                    "interrupted at_most_once task",
                                    "completed_at": utcnow_iso()})
                    unsafe_manual += 1
                else:
                    # idempotent but retries exhausted
                    self._store.transition(
                        task_id, TaskStatus.DEAD_LETTERED,
                        actor="recovery",
                        reason="interrupted and retries exhausted")
                    unsafe_manual += 1
            except Exception as exc:  # noqa: BLE001
                problems.append(f"interrupt_judge_failed:{task_id}:"
                                f"{exc}"[:200])

        # 3) RETRY_WAIT whose window elapsed while down → QUEUED
        for row in self._store.due_retry_wait(now):
            try:
                self._store.transition(
                    row["task_id"], TaskStatus.QUEUED,
                    actor="recovery",
                    reason="retry window elapsed during downtime",
                    expected=[TaskStatus.RETRY_WAIT],
                    fields={"next_retry_at": None,
                            "next_retry_epoch": None})
                promoted += 1
            except Exception as exc:  # noqa: BLE001
                problems.append(
                    f"retry_promote_failed:{row['task_id']}:{exc}"[:200])

        # 4) scheduler reconciliation
        if self._scheduler is not None:
            try:
                sched_stats = self._scheduler.recover()
                schedules_recovered = int(
                    sched_stats.get("rescheduled", 0))
            except Exception as exc:  # noqa: BLE001
                problems.append(f"scheduler_recover:{exc}"[:200])

        # 5) workflow reconciliation (completed steps not re-run)
        if self._workflows is not None:
            try:
                wf_stats = self._workflows.recover()
                workflows_recovered = int(
                    wf_stats.get("checked", 0))
            except Exception as exc:  # noqa: BLE001
                problems.append(f"workflow_recover:{exc}"[:200])

        # 6) outbox pending visibility (dispatcher will drain)
        if self._outbox is not None:
            try:
                outbox_pending = int(self._outbox.pending_count())
            except Exception as exc:  # noqa: BLE001
                problems.append(f"outbox_status:{exc}"[:200])

        # 7) integrity scan
        try:
            problems.extend(self._store.integrity_problems())
        except Exception as exc:  # noqa: BLE001
            problems.append(f"integrity_scan:{exc}"[:200])

        report = RecoveryReport(
            started_at=started, finished_at=utcnow_iso(),
            interrupted_tasks=interrupted, requeued=requeued,
            unsafe_manual=unsafe_manual, leases_expired=leases_expired,
            retry_wait_promoted=promoted,
            workflows_recovered=workflows_recovered,
            schedules_recovered=schedules_recovered,
            outbox_pending=outbox_pending,
            problems=tuple(problems))
        self._last_report = report
        # audit first (durable), then emit — emission never precedes
        # durable state
        self._store.add_audit("recovery.completed",
                              object_type="system",
                              object_id="recovery",
                              detail=report.as_dict())
        self._emit("background.recovery_completed", {
            "schema": "background.v1", **report.as_dict()})
        return report

    @property
    def last_report(self) -> RecoveryReport | None:
        return self._last_report
