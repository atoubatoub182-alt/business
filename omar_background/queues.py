"""QueueManager — persistent named queues with admission control.

Queues never silently discard work: every enqueue returns an
explicit :class:`~omar_background.types.EnqueueResult` (or raises a
typed error).  Capacity, payload size, pause state and global
pending limits are enforced before the row is written.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .errors import (
    BackgroundError,
    QueueFullError,
    QueueNotFoundError,
    QueuePausedError,
    TaskValidationError,
)
from .models import BackgroundTask, QueueDef, new_id, utcnow_iso
from .store import BackgroundStore
from .types import (
    EnqueueResult,
    Priority,
    QueueState,
    RetryPolicy,
    SideEffect,
    TaskStatus,
    TimeoutPolicy,
    validate_payload,
)


class QueueManager:
    def __init__(self, store: BackgroundStore, *,
                 default_capacity: int = 1000,
                 max_payload_bytes: int = 65536,
                 max_pending_tasks: int = 5000,
                 emit: Callable[[str, Mapping[str, Any]], None] | None =
                 None) -> None:
        self._store = store
        self._default_capacity = int(default_capacity)
        self._max_payload = int(max_payload_bytes)
        self._max_pending = int(max_pending_tasks)
        self._emit = emit or (lambda t, p: None)
        self._admission_rejections = 0
        self._enqueued_total = 0
        # fairness cursor for round-robin across queues
        self._rr_index = 0

    # -- queue registry ----------------------------------------------------
    def create_queue(self, queue_id: str, **kwargs: Any) -> QueueDef:
        q = QueueDef.create(
            queue_id,
            capacity=int(kwargs.pop("capacity",
                                    self._default_capacity)),
            max_payload_bytes=int(kwargs.pop("max_payload_bytes",
                                             self._max_payload)),
            priority=int(kwargs.pop("priority",
                                    int(Priority.NORMAL))),
            **kwargs)
        row = {
            "queue_id": q.queue_id, "name": q.name,
            "state": q.state.value, "capacity": q.capacity,
            "priority": q.priority, "weight": q.weight,
            "max_concurrency": q.max_concurrency,
            "max_payload_bytes": q.max_payload_bytes,
            "description": q.description, "created_at": q.created_at,
            "served_counter": 0, "version": 1,
        }
        self._store.upsert_queue(row)
        self._emit("background.queue_created", {
            "schema": "background.v1", "queue_id": q.queue_id})
        return q

    def ensure_default_queues(self) -> None:
        for qid in ("default", "maintenance"):
            if self._store.get_queue_row(qid) is None:
                self.create_queue(
                    qid,
                    description="system queue" if qid == "default"
                    else "reserved capacity for recovery/maintenance",
                    priority=(int(Priority.NORMAL) if qid == "default"
                              else int(Priority.CRITICAL)))

    def get_queue(self, queue_id: str) -> QueueDef:
        row = self._store.get_queue_row(queue_id)
        if row is None:
            raise QueueNotFoundError(
                f"queue not found: {queue_id}",
                context={"queue_id": queue_id})
        return self._row_to_def(row)

    def list_queues(self) -> list[QueueDef]:
        return [self._row_to_def(r) for r in self._store.list_queue_rows()]

    @staticmethod
    def _row_to_def(row: Mapping[str, Any]) -> QueueDef:
        return QueueDef(
            queue_id=row["queue_id"], name=row["name"],
            state=QueueState.coerce(row["state"])
            if hasattr(QueueState, "coerce") else QueueState(row["state"]),
            capacity=int(row["capacity"]),
            priority=int(row["priority"]),
            weight=float(row["weight"]),
            max_concurrency=int(row["max_concurrency"]),
            max_payload_bytes=int(row["max_payload_bytes"]),
            description=row.get("description") or "",
            created_at=row.get("created_at") or utcnow_iso(),
            version=int(row.get("version", 1)))

    def set_queue_state(self, queue_id: str, state: QueueState
                        ) -> QueueDef:
        row = self._store.get_queue_row(queue_id)
        if row is None:
            raise QueueNotFoundError(f"queue not found: {queue_id}")
        self._store.upsert_queue({
            **{k: v for k, v in row.items()
               if k not in ("namespace", "version")},
            "state": state.value})
        self._emit("background.queue_state_changed", {
            "schema": "background.v1", "queue_id": queue_id,
            "state": state.value})
        return self.get_queue(queue_id)

    def pause_queue(self, queue_id: str) -> QueueDef:
        return self.set_queue_state(queue_id, QueueState.PAUSED)

    def resume_queue(self, queue_id: str) -> QueueDef:
        return self.set_queue_state(queue_id, QueueState.ACTIVE)

    def drain_queue(self, queue_id: str) -> dict[str, Any]:
        """Mark draining (no new claims); report remaining depth."""
        q = self.get_queue(queue_id)
        self.set_queue_state(queue_id, QueueState.DRAINING)
        depth = self._store.queue_depth(queue_id)
        return {"queue_id": queue_id, "state": QueueState.DRAINING.value,
                "remaining": depth, "capacity": q.capacity}

    def shutdown_queue(self, queue_id: str) -> QueueDef:
        return self.set_queue_state(queue_id, QueueState.SHUTDOWN)

    # -- admission ---------------------------------------------------------
    def enqueue(
        self,
        task_type: str,
        payload: Mapping[str, Any] | None = None,
        *,
        queue_id: str = "default",
        priority: Priority | int | str = Priority.NORMAL,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
        parent_task_id: str | None = None,
        workflow_id: str | None = None,
        workflow_node_id: str | None = None,
        schedule_id: str | None = None,
        scheduled_at: str | None = None,
        timeout_seconds: float | None = None,
        retry_policy: RetryPolicy | None = None,
        max_attempts: int | None = None,
        side_effect: SideEffect | str = SideEffect.IDEMPOTENT,
        handler_version: str | None = None,
        payload_schema_version: str = "1",
        execution_metadata: Mapping[str, Any] | None = None,
        validate: bool = True,
    ) -> EnqueueResult:
        """Validate + persist a task; explicit admission result."""
        qrow = self._store.get_queue_row(queue_id)
        if qrow is None:
            raise QueueNotFoundError(
                f"queue not found: {queue_id}",
                context={"queue_id": queue_id})
        state = QueueState(qrow["state"])
        if state in (QueueState.PAUSED, QueueState.SHUTDOWN):
            self._admission_rejections += 1
            return EnqueueResult(
                admitted=False, code="queue_paused",
                reason=f"queue {queue_id} is {state.value}")
        if state is QueueState.DRAINING:
            self._admission_rejections += 1
            return EnqueueResult(
                admitted=False, code="queue_draining",
                reason=f"queue {queue_id} is draining")

        # idempotent re-submission
        if idempotency_key:
            existing = self._store.find_by_idempotency(idempotency_key)
            if existing is not None:
                return EnqueueResult(
                    admitted=True, task_id=existing.task_id,
                    duplicate=True, code="duplicate",
                    reason="idempotency key matched existing task")

        # global pending bound (backpressure — never silent discard)
        pending = self._store.count_tasks(status=TaskStatus.QUEUED.value)
        pending += self._store.count_tasks(
            status=TaskStatus.SCHEDULED.value)
        if pending >= self._max_pending:
            self._admission_rejections += 1
            return EnqueueResult(
                admitted=False, code="backpressure",
                reason=f"global pending limit {self._max_pending} "
                       "reached")

        capacity = int(qrow["capacity"])
        depth = self._store.queue_depth(queue_id)
        if depth >= capacity:
            self._admission_rejections += 1
            return EnqueueResult(
                admitted=False, code="queue_full",
                reason=f"queue {queue_id} at capacity {capacity}")

        max_payload = int(qrow["max_payload_bytes"])
        try:
            data = validate_payload(payload, max_bytes=max_payload)
        except TaskValidationError as exc:
            self._admission_rejections += 1
            return EnqueueResult(
                admitted=False, code="payload_invalid",
                reason=str(exc))

        if validate and handler_version is None:
            # registry validation happens at the engine facade; the
            # queue itself stays registry-agnostic (unit-testable)
            pass

        task = BackgroundTask.create(
            task_type,
            queue_id=queue_id, payload=data,
            priority=priority,
            handler_version=handler_version or "1",
            timeout_seconds=(timeout_seconds if timeout_seconds
                             is not None else 300.0),
            retry_policy=retry_policy,
            max_attempts=max_attempts,
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            parent_task_id=parent_task_id,
            workflow_id=workflow_id,
            workflow_node_id=workflow_node_id,
            schedule_id=schedule_id,
            side_effect=side_effect,
            scheduled_at=scheduled_at,
            payload_schema_version=payload_schema_version,
            execution_metadata=execution_metadata)
        stored = self._store.insert_task(task)
        if stored.task_id != task.task_id:
            # idempotent insert raced — treat as duplicate
            return EnqueueResult(
                admitted=True, task_id=stored.task_id,
                duplicate=True, code="duplicate",
                reason="concurrent identical submission")

        # CREATED → QUEUED (or SCHEDULED stays until due)
        if stored.status is TaskStatus.CREATED:
            stored = self._store.transition(
                stored.task_id, TaskStatus.QUEUED, actor="queue",
                reason="enqueued")
        self._enqueued_total += 1
        self._emit("background.task_enqueued", {
            "schema": "background.v1", "task_id": stored.task_id,
            "task_type": stored.task_type, "queue_id": queue_id,
            "priority": int(Priority.coerce(priority))})
        return EnqueueResult(
            admitted=True, task_id=stored.task_id, code="admitted",
            reason="queued")

    # -- inspection --------------------------------------------------------
    def get_queue_status(self, queue_id: str) -> dict[str, Any]:
        q = self.get_queue(queue_id)
        by_status = self._store.queue_depth_by_status(queue_id)
        return {
            "queue_id": q.queue_id, "name": q.name,
            "state": q.state.value, "capacity": q.capacity,
            "depth": by_status.get(TaskStatus.QUEUED.value, 0),
            "scheduled": by_status.get(TaskStatus.SCHEDULED.value, 0),
            "running": by_status.get(TaskStatus.RUNNING.value, 0)
            + by_status.get(TaskStatus.CLAIMED.value, 0),
            "by_status": by_status,
            "max_concurrency": q.max_concurrency,
            "weight": q.weight,
            "backpressure": by_status.get(TaskStatus.QUEUED.value, 0)
            >= q.capacity,
            "admission_rejections": self._admission_rejections,
            "enqueued_total": self._enqueued_total,
        }

    def list_queue_statuses(self) -> list[dict[str, Any]]:
        return [self.get_queue_status(q.queue_id)
                for q in self.list_queues()]

    # -- fair queue selection --------------------------------------------
    def dispatchable_queue_ids(self) -> list[str]:
        """Round-robin order over active queues with pending work."""
        rows = [r for r in self._store.list_queue_rows()
                if r["state"] == QueueState.ACTIVE.value]
        rows.sort(key=lambda r: r["queue_id"])
        if not rows:
            return []
        n = len(rows)
        start = self._rr_index % n
        ordered = rows[start:] + rows[:start]
        self._rr_index = (self._rr_index + 1) % n
        out: list[str] = []
        for r in ordered:
            if self._store.queue_depth(r["queue_id"]) > 0:
                out.append(r["queue_id"])
        return out

    def stats(self) -> dict[str, Any]:
        return {
            "queues": len(self.list_queues()),
            "enqueued_total": self._enqueued_total,
            "admission_rejections": self._admission_rejections,
            "pending": self._store.count_tasks(
                status=TaskStatus.QUEUED.value),
        }
