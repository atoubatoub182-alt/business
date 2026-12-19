"""Error hierarchy for the background execution infrastructure.

Every error carries a stable ``code`` and structured ``context`` so
failures are diagnosable from logs/events without leaking payloads.
"""

from __future__ import annotations

from typing import Any

from omar_core.errors import OmarError


class BackgroundError(OmarError):
    code = "BACKGROUND_ERROR"


class BackgroundConfigError(BackgroundError):
    code = "BACKGROUND_CONFIG"


class TaskValidationError(BackgroundError):
    code = "TASK_INVALID"


class TaskStateError(BackgroundError):
    code = "TASK_STATE"


class InvalidTransitionError(TaskStateError):
    code = "TASK_TRANSITION_INVALID"


class HandlerNotRegisteredError(BackgroundError):
    code = "HANDLER_NOT_REGISTERED"


class HandlerAlreadyRegisteredError(BackgroundError):
    code = "HANDLER_ALREADY_REGISTERED"


class QueueError(BackgroundError):
    code = "QUEUE_ERROR"


class QueueNotFoundError(QueueError):
    code = "QUEUE_NOT_FOUND"


class QueueFullError(QueueError):
    code = "QUEUE_FULL"


class QueuePausedError(QueueError):
    code = "QUEUE_PAUSED"


class DuplicateTaskError(BackgroundError):
    code = "TASK_DUPLICATE"


class StaleLeaseError(BackgroundError):
    """A worker tried to mutate a task it no longer owns (fencing)."""
    code = "STALE_LEASE"


class WorkerError(BackgroundError):
    code = "WORKER_ERROR"


class WorkerCapacityError(WorkerError):
    code = "WORKER_CAPACITY"


class RetryExhaustedError(BackgroundError):
    code = "RETRY_EXHAUSTED"


class ScheduleError(BackgroundError):
    code = "SCHEDULE_ERROR"


class ScheduleNotFoundError(ScheduleError):
    code = "SCHEDULE_NOT_FOUND"


class WorkflowError(BackgroundError):
    code = "WORKFLOW_ERROR"


class WorkflowNotFoundError(WorkflowError):
    code = "WORKFLOW_NOT_FOUND"


class WorkflowCycleError(WorkflowError):
    code = "WORKFLOW_CYCLE"


class WorkflowLimitError(WorkflowError):
    code = "WORKFLOW_LIMIT"


class OutboxError(BackgroundError):
    code = "OUTBOX_ERROR"


class RecoveryError(BackgroundError):
    code = "RECOVERY_ERROR"


class BackgroundUnavailableError(BackgroundError):
    """A dependency the task needs is not available (honest fail)."""
    code = "BACKGROUND_UNAVAILABLE"


class CancellationError(BackgroundError):
    code = "TASK_CANCELLED"


class TaskTimeoutError(BackgroundError):
    code = "TASK_TIMEOUT"
