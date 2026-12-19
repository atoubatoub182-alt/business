"""Typed records for the background execution system.

Frozen dataclasses with stable content-derived ids, ISO-8601
``+00:00`` timestamps and explicit version columns.  Payloads and
results are JSON data — never executable instructions.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from .errors import TaskValidationError
from .types import (
    DeliveryGuarantee,
    FailureCategory,
    FailurePolicy,
    MissedRunPolicy,
    NodeStatus,
    OutboxStatus,
    Priority,
    QueueState,
    RetryPolicy,
    ScheduleKind,
    ScheduleState,
    SideEffect,
    TaskStatus,
    TimeoutPolicy,
    WorkflowStatus,
)

UTC = timezone.utc


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def now_epoch() -> int:
    return int(datetime.now(UTC).timestamp())


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def content_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False,
                     default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def iso(value: str | datetime | None, *, field_name: str = "at"
        ) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat(timespec="seconds")
    text = str(value).strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise TaskValidationError(
            f"invalid {field_name}: {text!r}",
            context={"field": field_name, "value": text}) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def epoch_of(iso_ts: str | None) -> int:
    if not iso_ts:
        return 0
    dt = datetime.fromisoformat(iso_ts)
    return int(dt.timestamp())


# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class BackgroundTask:
    """One unit of background work (the central record)."""

    task_id: str
    task_type: str
    handler_version: str
    queue_id: str
    status: TaskStatus = TaskStatus.CREATED
    priority: Priority = Priority.NORMAL
    payload: Mapping[str, Any] = field(default_factory=dict)
    payload_schema_version: str = "1"
    created_at: str = field(default_factory=utcnow_iso)
    created_epoch: int = field(default_factory=now_epoch)
    scheduled_at: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    heartbeat_at: str | None = None
    timeout_seconds: float = 300.0
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    attempt_count: int = 0
    max_attempts: int = 3
    idempotency_key: str | None = None
    correlation_id: str | None = None
    parent_task_id: str | None = None
    workflow_id: str | None = None
    workflow_node_id: str | None = None
    schedule_id: str | None = None
    side_effect: SideEffect = SideEffect.IDEMPOTENT
    execution_metadata: Mapping[str, Any] = field(default_factory=dict)
    result_ref: str | None = None
    result_summary: str | None = None
    error_category: str | None = None
    error_message: str | None = None
    cancel_requested: bool = False
    lease_token: str | None = None
    lease_owner: str | None = None
    lease_expires_at: str | None = None
    execution_generation: int = 0
    next_retry_at: str | None = None
    version: int = 1

    @classmethod
    def create(
        cls,
        task_type: str,
        *,
        task_id: str | None = None,
        queue_id: str = "default",
        payload: Mapping[str, Any] | None = None,
        priority: Priority | int | str = Priority.NORMAL,
        handler_version: str = "1",
        timeout_seconds: float = 300.0,
        retry_policy: RetryPolicy | None = None,
        max_attempts: int | None = None,
        idempotency_key: str | None = None,
        correlation_id: str | None = None,
        parent_task_id: str | None = None,
        workflow_id: str | None = None,
        workflow_node_id: str | None = None,
        schedule_id: str | None = None,
        side_effect: SideEffect | str = SideEffect.IDEMPOTENT,
        scheduled_at: str | None = None,
        payload_schema_version: str = "1",
        execution_metadata: Mapping[str, Any] | None = None,
    ) -> "BackgroundTask":
        if not task_type or not str(task_type).strip():
            raise TaskValidationError("task_type required")
        if len(str(task_type)) > 128:
            raise TaskValidationError("task_type too long")
        rp = retry_policy or RetryPolicy()
        se = (side_effect if isinstance(side_effect, SideEffect)
              else SideEffect(str(side_effect)))
        return cls(
            task_id=task_id or new_id("tsk"),
            task_type=str(task_type),
            handler_version=str(handler_version),
            queue_id=str(queue_id),
            status=TaskStatus.SCHEDULED if scheduled_at
            else TaskStatus.CREATED,
            priority=Priority.coerce(priority),
            payload=dict(payload or {}),
            payload_schema_version=str(payload_schema_version),
            scheduled_at=iso(scheduled_at, field_name="scheduled_at"),
            timeout_seconds=float(timeout_seconds),
            retry_policy=rp,
            max_attempts=int(max_attempts or rp.max_attempts),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            parent_task_id=parent_task_id,
            workflow_id=workflow_id,
            workflow_node_id=workflow_node_id,
            schedule_id=schedule_id,
            side_effect=se,
            execution_metadata=dict(execution_metadata or {}),
        )

    @property
    def is_terminal(self) -> bool:
        from .types import TERMINAL_STATUSES
        return self.status in TERMINAL_STATUSES

    def as_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id, "task_type": self.task_type,
            "handler_version": self.handler_version,
            "queue_id": self.queue_id, "status": self.status.value,
            "priority": int(self.priority),
            "payload": dict(self.payload),
            "payload_schema_version": self.payload_schema_version,
            "created_at": self.created_at,
            "scheduled_at": self.scheduled_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "heartbeat_at": self.heartbeat_at,
            "timeout_seconds": self.timeout_seconds,
            "retry_policy": self.retry_policy.as_dict(),
            "attempt_count": self.attempt_count,
            "max_attempts": self.max_attempts,
            "idempotency_key": self.idempotency_key,
            "correlation_id": self.correlation_id,
            "parent_task_id": self.parent_task_id,
            "workflow_id": self.workflow_id,
            "workflow_node_id": self.workflow_node_id,
            "schedule_id": self.schedule_id,
            "side_effect": self.side_effect.value,
            "execution_metadata": dict(self.execution_metadata),
            "result_ref": self.result_ref,
            "result_summary": self.result_summary,
            "error_category": self.error_category,
            "error_message": self.error_message,
            "cancel_requested": self.cancel_requested,
            "execution_generation": self.execution_generation,
            "next_retry_at": self.next_retry_at,
            "version": self.version,
        }


@dataclass(frozen=True)
class TaskAttempt:
    attempt_id: str
    task_id: str
    attempt_no: int
    worker_id: str
    started_at: str
    finished_at: str | None = None
    outcome: str | None = None          # succeeded|failed|timeout|cancelled
    error_category: str | None = None
    error_message: str | None = None
    duration_ms: int | None = None
    lease_token: str | None = None
    execution_generation: int = 0

    @classmethod
    def create(cls, task_id: str, attempt_no: int, worker_id: str,
               *, lease_token: str | None = None,
               execution_generation: int = 0) -> "TaskAttempt":
        return cls(
            attempt_id=new_id("att"), task_id=task_id,
            attempt_no=int(attempt_no), worker_id=str(worker_id),
            started_at=utcnow_iso(), lease_token=lease_token,
            execution_generation=int(execution_generation))


@dataclass(frozen=True)
class TaskTransition:
    transition_id: str
    task_id: str
    from_status: str
    to_status: str
    at: str
    actor: str = "system"
    reason: str = ""
    generation: int = 0

    @classmethod
    def create(cls, task_id: str, from_status: str, to_status: str,
               *, actor: str = "system", reason: str = "",
               generation: int = 0) -> "TaskTransition":
        # microsecond precision keeps the ledger strictly ordered
        # (second-level stamps tie and break replay assertions)
        at = datetime.now(UTC).isoformat(timespec="microseconds")
        return cls(
            transition_id=new_id("trn"), task_id=task_id,
            from_status=str(from_status), to_status=str(to_status),
            at=at, actor=actor, reason=str(reason)[:500],
            generation=int(generation))


@dataclass(frozen=True)
class QueueDef:
    queue_id: str
    name: str
    state: QueueState = QueueState.ACTIVE
    capacity: int = 1000
    priority: int = int(Priority.NORMAL)
    weight: float = 1.0
    max_concurrency: int = 0            # 0 = unlimited (global applies)
    max_payload_bytes: int = 65536
    description: str = ""
    created_at: str = field(default_factory=utcnow_iso)
    version: int = 1

    @classmethod
    def create(cls, queue_id: str, *, name: str | None = None,
               capacity: int = 1000, weight: float = 1.0,
               priority: int = 2,
               max_concurrency: int = 0,
               max_payload_bytes: int = 65536,
               description: str = "") -> "QueueDef":
        if not queue_id or len(str(queue_id)) > 64:
            raise TaskValidationError("queue_id must be 1..64 chars")
        if capacity < 1:
            raise TaskValidationError("capacity must be >= 1")
        if weight <= 0:
            raise TaskValidationError("weight must be > 0")
        return cls(queue_id=str(queue_id),
                   name=str(name or queue_id), capacity=int(capacity),
                   priority=int(priority),
                   weight=float(weight),
                   max_concurrency=int(max_concurrency),
                   max_payload_bytes=int(max_payload_bytes),
                   description=str(description)[:500])


@dataclass(frozen=True)
class WorkerRecord:
    worker_id: str
    state: str = "idle"                 # starting|idle|busy|stopping|stopped|failed
    started_at: str = field(default_factory=utcnow_iso)
    heartbeat_at: str = field(default_factory=utcnow_iso)
    tasks_completed: int = 0
    tasks_failed: int = 0
    current_task_id: str | None = None
    last_error: str | None = None
    pid: int = 0
    version: int = 1


@dataclass(frozen=True)
class ScheduleDef:
    schedule_id: str
    name: str
    task_type: str
    kind: ScheduleKind
    state: ScheduleState = ScheduleState.ENABLED
    payload: Mapping[str, Any] = field(default_factory=dict)
    queue_id: str = "default"
    priority: Priority = Priority.NORMAL
    interval_seconds: int | None = None
    hour: int | None = None             # local-time hour for daily/hourly
    minute: int = 0
    weekday: int | None = None          # 0=Mon .. 6=Sun for weekly
    timezone_name: str = "UTC"
    next_run_at: str | None = None
    last_run_at: str | None = None
    last_status: str | None = None
    missed_policy: MissedRunPolicy = MissedRunPolicy.SKIP
    max_concurrent: int = 1
    max_catchup: int = 5
    catchup_count: int = 0
    created_at: str = field(default_factory=utcnow_iso)
    updated_at: str = field(default_factory=utcnow_iso)
    version: int = 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "schedule_id": self.schedule_id, "name": self.name,
            "task_type": self.task_type, "kind": self.kind.value,
            "state": self.state.value, "payload": dict(self.payload),
            "queue_id": self.queue_id, "priority": int(self.priority),
            "interval_seconds": self.interval_seconds,
            "hour": self.hour, "minute": self.minute,
            "weekday": self.weekday, "timezone_name": self.timezone_name,
            "next_run_at": self.next_run_at,
            "last_run_at": self.last_run_at,
            "last_status": self.last_status,
            "missed_policy": self.missed_policy.value,
            "max_concurrent": self.max_concurrent,
            "version": self.version,
        }


@dataclass(frozen=True)
class ScheduleRun:
    run_id: str
    schedule_id: str
    planned_at: str
    fired_at: str | None = None
    status: str = "pending"             # pending|enqueued|skipped|rejected|failed
    task_id: str | None = None
    note: str = ""

    @classmethod
    def create(cls, schedule_id: str, planned_at: str) -> "ScheduleRun":
        return cls(run_id=new_id("run"), schedule_id=schedule_id,
                   planned_at=planned_at)


@dataclass(frozen=True)
class WorkflowDef:
    workflow_id: str
    workflow_type: str
    version: str = "1"
    status: WorkflowStatus = WorkflowStatus.PENDING
    input: Mapping[str, Any] = field(default_factory=dict)
    failure_policy: FailurePolicy = FailurePolicy.STOP_ON_FAILURE
    created_at: str = field(default_factory=utcnow_iso)
    started_at: str | None = None
    completed_at: str | None = None
    output: Mapping[str, Any] | None = None
    error_message: str | None = None
    deadline_at: str | None = None
    cancel_requested: bool = False
    recovery_count: int = 0
    version: int = 1


@dataclass(frozen=True)
class WorkflowNode:
    node_id: str
    workflow_id: str
    node_key: str                       # stable key inside the graph
    task_type: str
    status: NodeStatus = NodeStatus.PENDING
    payload: Mapping[str, Any] = field(default_factory=dict)
    condition: Mapping[str, Any] | None = None
    depends_on: tuple[str, ...] = ()    # node_keys
    task_id: str | None = None
    result: Mapping[str, Any] | None = None
    fan_out_field: str | None = None    # input path for fan-out nodes
    max_fan_out: int = 0
    compensation_type: str | None = None
    attempts: int = 0
    updated_at: str = field(default_factory=utcnow_iso)
    version: int = 1


@dataclass(frozen=True)
class OutboxRecord:
    outbox_id: str
    topic: str
    payload: Mapping[str, Any]
    source: str = "background"
    status: OutboxStatus = OutboxStatus.PENDING
    attempts: int = 0
    max_attempts: int = 5
    next_attempt_at: str | None = None
    created_at: str = field(default_factory=utcnow_iso)
    delivered_at: str | None = None
    last_error: str | None = None
    correlation_id: str | None = None
    route_ids: tuple[str, ...] = ()
    version: int = 1

    @classmethod
    def create(cls, topic: str, payload: Mapping[str, Any], *,
               source: str = "background",
               correlation_id: str | None = None,
               max_attempts: int = 5) -> "OutboxRecord":
        if not topic or not isinstance(topic, str):
            raise TaskValidationError("topic required")
        return cls(outbox_id=new_id("obx"), topic=topic,
                   payload=dict(payload), source=source,
                   max_attempts=int(max_attempts),
                   next_attempt_at=utcnow_iso(),
                   correlation_id=correlation_id)


@dataclass(frozen=True)
class DeadLetter:
    dlq_id: str
    object_type: str                    # task|outbox|event|schedule
    object_id: str
    reason: str
    error_category: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utcnow_iso)
    retried: bool = False
    version: int = 1

    @classmethod
    def create(cls, object_type: str, object_id: str, reason: str,
               error_category: str,
               payload: Mapping[str, Any] | None = None) -> "DeadLetter":
        return cls(dlq_id=new_id("dlq"), object_type=object_type,
                   object_id=object_id, reason=str(reason)[:1000],
                   error_category=str(error_category),
                   payload=dict(payload or {}))


@dataclass(frozen=True)
class EventRoute:
    route_id: str
    topic_pattern: str                  # fnmatch pattern
    task_type: str
    enabled: bool = True
    payload_path: str = ""              # optional nested payload source
    guarantee: DeliveryGuarantee = DeliveryGuarantee.AT_LEAST_ONCE
    created_at: str = field(default_factory=utcnow_iso)
    version: int = 1

    @classmethod
    def create(cls, topic_pattern: str, task_type: str, *,
               payload_path: str = "",
               guarantee: DeliveryGuarantee | str =
               DeliveryGuarantee.AT_LEAST_ONCE) -> "EventRoute":
        if not topic_pattern:
            raise TaskValidationError("topic_pattern required")
        g = (guarantee if isinstance(guarantee, DeliveryGuarantee)
             else DeliveryGuarantee(str(guarantee)))
        digest = content_hash({"t": topic_pattern, "y": task_type,
                               "p": payload_path})[:20]
        return cls(route_id=f"rte-{digest}", topic_pattern=topic_pattern,
                   task_type=str(task_type), payload_path=payload_path,
                   guarantee=g)


@dataclass(frozen=True)
class RecoveryReport:
    started_at: str
    finished_at: str
    interrupted_tasks: int = 0
    requeued: int = 0
    unsafe_manual: int = 0
    leases_expired: int = 0
    retry_wait_promoted: int = 0
    workflows_recovered: int = 0
    schedules_recovered: int = 0
    outbox_pending: int = 0
    problems: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "interrupted_tasks": self.interrupted_tasks,
            "requeued": self.requeued,
            "unsafe_manual": self.unsafe_manual,
            "leases_expired": self.leases_expired,
            "retry_wait_promoted": self.retry_wait_promoted,
            "workflows_recovered": self.workflows_recovered,
            "schedules_recovered": self.schedules_recovered,
            "outbox_pending": self.outbox_pending,
            "problems": list(self.problems),
        }
