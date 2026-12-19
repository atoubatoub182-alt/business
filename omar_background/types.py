"""Enums, state transitions and policy value objects.

The task lifecycle is a strict state machine: every transition is
validated against :data:`VALID_TRANSITIONS`; invalid transitions
raise :class:`~omar_background.errors.InvalidTransitionError`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from .errors import InvalidTransitionError, TaskValidationError


class TaskStatus(str, Enum):
    CREATED = "created"
    QUEUED = "queued"
    SCHEDULED = "scheduled"
    CLAIMED = "claimed"
    RUNNING = "running"
    RETRY_WAIT = "retry_wait"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    DEAD_LETTERED = "dead_lettered"
    INTERRUPTED = "interrupted"
    RECOVERY_PENDING = "recovery_pending"

    @classmethod
    def coerce(cls, value: "TaskStatus | str") -> "TaskStatus":
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError as exc:
            raise TaskValidationError(
                f"unknown task status {value!r}",
                context={"value": str(value)},
            ) from exc


#: Legal state transitions (anything not listed is rejected).
VALID_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.CREATED: frozenset({
        TaskStatus.QUEUED, TaskStatus.SCHEDULED,
        TaskStatus.CANCELLED, TaskStatus.FAILED}),
    TaskStatus.QUEUED: frozenset({
        TaskStatus.CLAIMED, TaskStatus.CANCEL_REQUESTED,
        TaskStatus.CANCELLED, TaskStatus.FAILED}),
    TaskStatus.SCHEDULED: frozenset({
        TaskStatus.QUEUED, TaskStatus.CANCEL_REQUESTED,
        TaskStatus.CANCELLED, TaskStatus.FAILED}),
    TaskStatus.CLAIMED: frozenset({
        TaskStatus.RUNNING, TaskStatus.RETRY_WAIT,
        TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED,
        TaskStatus.FAILED, TaskStatus.TIMED_OUT,
        TaskStatus.INTERRUPTED, TaskStatus.DEAD_LETTERED}),
    TaskStatus.RUNNING: frozenset({
        TaskStatus.SUCCEEDED, TaskStatus.FAILED,
        TaskStatus.RETRY_WAIT, TaskStatus.CANCEL_REQUESTED,
        TaskStatus.CANCELLED, TaskStatus.TIMED_OUT,
        TaskStatus.INTERRUPTED, TaskStatus.DEAD_LETTERED}),
    TaskStatus.RETRY_WAIT: frozenset({
        TaskStatus.QUEUED, TaskStatus.DEAD_LETTERED,
        TaskStatus.CANCELLED, TaskStatus.CANCEL_REQUESTED,
        TaskStatus.FAILED}),
    TaskStatus.CANCEL_REQUESTED: frozenset({
        TaskStatus.CANCELLED, TaskStatus.SUCCEEDED,
        TaskStatus.FAILED, TaskStatus.TIMED_OUT,
        TaskStatus.INTERRUPTED}),
    TaskStatus.INTERRUPTED: frozenset({
        TaskStatus.RECOVERY_PENDING, TaskStatus.CANCELLED,
        TaskStatus.FAILED, TaskStatus.DEAD_LETTERED}),
    TaskStatus.RECOVERY_PENDING: frozenset({
        TaskStatus.QUEUED, TaskStatus.FAILED,
        TaskStatus.CANCELLED, TaskStatus.DEAD_LETTERED}),
    # terminal states
    TaskStatus.SUCCEEDED: frozenset(),
    TaskStatus.FAILED: frozenset({TaskStatus.QUEUED}),   # manual retry
    TaskStatus.CANCELLED: frozenset(),
    TaskStatus.TIMED_OUT: frozenset({TaskStatus.QUEUED}),  # manual
    TaskStatus.DEAD_LETTERED: frozenset({TaskStatus.QUEUED}),  # manual
}

TERMINAL_STATUSES = frozenset({
    TaskStatus.SUCCEEDED, TaskStatus.FAILED,
    TaskStatus.CANCELLED, TaskStatus.TIMED_OUT,
    TaskStatus.DEAD_LETTERED,
})

#: Statuses from which a worker may claim work.
CLAIMABLE_STATUSES = (TaskStatus.QUEUED.value,)

#: Statuses that count as "in flight" for concurrency limits.
ACTIVE_STATUSES = (
    TaskStatus.CLAIMED.value, TaskStatus.RUNNING.value,
    TaskStatus.CANCEL_REQUESTED.value,
)


def check_transition(old: TaskStatus | str, new: TaskStatus | str) -> TaskStatus:
    """Validate ``old → new``; return the coerced target or raise."""
    o = TaskStatus.coerce(old)
    n = TaskStatus.coerce(new)
    if o is n:
        return n
    allowed = VALID_TRANSITIONS.get(o, frozenset())
    if n not in allowed:
        raise InvalidTransitionError(
            f"invalid task transition {o.value} → {n.value}",
            context={"from": o.value, "to": n.value,
                     "allowed": sorted(s.value for s in allowed)},
        )
    return n


class Priority(int, Enum):
    """Priority classes — higher value runs first."""
    CRITICAL = 4      # reserved: recovery / maintenance
    HIGH = 3
    NORMAL = 2
    LOW = 1
    BACKGROUND = 0

    @classmethod
    def coerce(cls, value: "Priority | int | str") -> "Priority":
        if isinstance(value, cls):
            return value
        try:
            return cls(int(value))
        except (ValueError, TypeError) as exc:
            raise TaskValidationError(
                f"invalid priority {value!r}",
                context={"value": str(value)}) from exc


class FailureCategory(str, Enum):
    VALIDATION = "validation"
    CONFIGURATION = "configuration"
    PERMANENT = "permanent"
    TRANSIENT = "transient"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    WORKER_FAILURE = "worker_failure"
    CANCELLATION = "cancellation"
    PERSISTENCE = "persistence"
    UNKNOWN = "unknown"


#: Categories that are retried by default.
RETRYABLE_CATEGORIES = frozenset({
    FailureCategory.TRANSIENT,
    FailureCategory.PROVIDER_UNAVAILABLE,
    FailureCategory.RATE_LIMITED,
    FailureCategory.TIMEOUT,
    FailureCategory.WORKER_FAILURE,
    FailureCategory.PERSISTENCE,
})


class SideEffect(str, Enum):
    """Declared side-effect level of a handler (recovery safety)."""
    PURE = "pure"                # safe to re-run any time
    IDEMPOTENT = "idempotent"    # safe to re-run with same input
    AT_MOST_ONCE = "at_most_once"  # unsafe to re-run after interrupt


class MissedRunPolicy(str, Enum):
    SKIP = "skip"
    RUN_ONCE = "run_once"
    CATCH_UP_BOUNDED = "catch_up_bounded"
    REJECT = "reject"


class FailurePolicy(str, Enum):
    STOP_ON_FAILURE = "stop_on_failure"
    CONTINUE_INDEPENDENT = "continue_independent"
    RETRY_FAILED_STEP = "retry_failed_step"
    COMPENSATION_REQUIRED = "compensation_required"
    MANUAL_INTERVENTION = "manual_intervention"


class ScheduleState(str, Enum):
    ENABLED = "enabled"
    PAUSED = "paused"
    DISABLED = "disabled"
    ERROR = "error"


class ScheduleKind(str, Enum):
    ONE_TIME = "one_time"
    INTERVAL = "interval"
    HOURLY = "hourly"
    DAILY = "daily"
    WEEKLY = "weekly"


class QueueState(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    DRAINING = "draining"
    SHUTDOWN = "shutdown"


class OutboxStatus(str, Enum):
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"          # retry scheduled
    DEAD_LETTERED = "dead_lettered"
    REPLAYED = "replayed"


class WorkflowStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"        # manual intervention required
    COMPENSATING = "compensating"


class NodeStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"        # condition evaluated false
    CANCELLED = "cancelled"
    WAITING_FAN_IN = "waiting_fan_in"


class DeliveryGuarantee(str, Enum):
    """Documented side-effect semantics for handlers/routes."""
    AT_MOST_ONCE = "at_most_once"
    AT_LEAST_ONCE = "at_least_once"
    EFFECTIVELY_ONCE = "effectively_once"


# ---------------------------------------------------------------------------
# retry policy
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff with full jitter."""

    max_attempts: int = 3
    base_delay_seconds: float = 1.0
    max_delay_seconds: float = 60.0
    jitter: float = 0.2            # ± fraction of the delay
    retryable_categories: tuple[str, ...] = tuple(
        sorted(c.value for c in RETRYABLE_CATEGORIES))

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise TaskValidationError("max_attempts must be >= 1")
        if self.base_delay_seconds < 0 or self.max_delay_seconds < 0:
            raise TaskValidationError("delays must be >= 0")
        if not 0.0 <= self.jitter <= 1.0:
            raise TaskValidationError("jitter must be within [0, 1]")

    def is_retryable(self, category: FailureCategory | str) -> bool:
        cat = (category.value if isinstance(category, FailureCategory)
               else str(category))
        return cat in self.retryable_categories

    def delay_for(self, attempt: int, *, random_fn=None) -> float:
        """Backoff for the given 1-based attempt (jitter bounded)."""
        import random as _random
        rng = random_fn or _random.random
        exp = min(self.base_delay_seconds * (2 ** max(0, attempt - 1)),
                  self.max_delay_seconds)
        if self.jitter <= 0:
            return exp
        spread = exp * self.jitter
        return max(0.0, exp - spread + rng() * 2 * spread)

    def as_dict(self) -> dict[str, Any]:
        return {
            "max_attempts": self.max_attempts,
            "base_delay_seconds": self.base_delay_seconds,
            "max_delay_seconds": self.max_delay_seconds,
            "jitter": self.jitter,
            "retryable_categories": list(self.retryable_categories),
        }


@dataclass(frozen=True)
class TimeoutPolicy:
    """Execution + queue-wait deadlines (seconds; 0 = none)."""

    execution_seconds: float = 300.0
    queue_wait_seconds: float = 0.0

    def __post_init__(self) -> None:
        if self.execution_seconds < 0 or self.queue_wait_seconds < 0:
            raise TaskValidationError("timeouts must be >= 0")

    def as_dict(self) -> dict[str, Any]:
        return {"execution_seconds": self.execution_seconds,
                "queue_wait_seconds": self.queue_wait_seconds}


@dataclass(frozen=True)
class CancelToken:
    """Cooperative cancellation flag shared with running handlers."""

    _event: Any = field(repr=False, default=None)

    @classmethod
    def create(cls) -> "CancelToken":
        import threading
        return cls(_event=threading.Event())

    def cancel(self) -> None:
        if self._event is not None:
            self._event.set()

    @property
    def cancelled(self) -> bool:
        return bool(self._event is not None and self._event.is_set())

    def raise_if_cancelled(self) -> None:
        from .errors import CancellationError
        if self.cancelled:
            raise CancellationError("task cancellation requested")


@dataclass(frozen=True)
class EnqueueResult:
    """Explicit admission outcome — queues never drop silently."""

    admitted: bool
    task_id: str | None = None
    reason: str = ""
    code: str = ""
    duplicate: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"admitted": self.admitted, "task_id": self.task_id,
                "reason": self.reason, "code": self.code,
                "duplicate": self.duplicate}


def validate_payload(payload: Any, *, max_bytes: int) -> dict[str, Any]:
    """JSON-only payload validation (never pickle, never executable)."""
    import json
    if payload is None:
        return {}
    if not isinstance(payload, Mapping):
        raise TaskValidationError(
            "payload must be a JSON object",
            context={"type": type(payload).__name__})
    try:
        raw = json.dumps(dict(payload), sort_keys=True,
                         ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:
        raise TaskValidationError(
            "payload is not JSON-serializable",
            context={"error": str(exc)[:200]}) from exc
    if len(raw.encode("utf-8")) > max_bytes:
        raise TaskValidationError(
            "payload exceeds size limit",
            context={"size": len(raw.encode('utf-8')),
                     "max_bytes": max_bytes})
    return dict(payload)
