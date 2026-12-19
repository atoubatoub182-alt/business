"""omar_background — reliable, persistent, observable background
execution for AI OMAR Ω.

Execution safety contract (see docs/background/*):

* Only explicitly registered, schema-validated handlers run — a task
  row can never name an import target or evaluate payload code
  (no pickle, no eval).
* Task state lives in 14 validated states; every transition is
  persisted, guarded (lease + fencing generation) and auditable.
* Side effects are declared (``pure`` / ``idempotent`` /
  ``at_most_once``); recovery never assumes an interrupted side
  effect is safe to repeat.
* Delivery semantics are explicit: queues are at-least-once with
  idempotency keys for effectively-once deduplication; the outbox
  bridges the in-memory EventBus to durable at-least-once delivery.
"""

from .config import BackgroundConfig
from .errors import (
    BackgroundConfigError,
    BackgroundError,
    BackgroundUnavailableError,
    CancellationError,
    DuplicateTaskError,
    HandlerAlreadyRegisteredError,
    HandlerNotRegisteredError,
    InvalidTransitionError,
    OutboxError,
    QueueError,
    QueueFullError,
    QueueNotFoundError,
    QueuePausedError,
    RecoveryError,
    RetryExhaustedError,
    ScheduleError,
    ScheduleNotFoundError,
    StaleLeaseError,
    TaskStateError,
    TaskTimeoutError,
    TaskValidationError,
    WorkerCapacityError,
    WorkerError,
    WorkflowCycleError,
    WorkflowError,
    WorkflowLimitError,
    WorkflowNotFoundError,
)
from .executor import ExecutionOutcome, TaskExecutor
from .models import (
    BackgroundTask,
    DeadLetter,
    EventRoute,
    OutboxRecord,
    QueueDef,
    RecoveryReport,
    ScheduleDef,
    ScheduleRun,
    TaskAttempt,
    TaskTransition,
    WorkerRecord,
    WorkflowDef,
    WorkflowNode,
    content_hash,
    new_id,
    utcnow_iso,
)
from .monitor import BackgroundMonitor, Metrics
from .module import BackgroundModule, SERVICE_NAME
from .outbox import OutboxManager
from .queues import QueueManager
from .registry import TaskContext, TaskHandlerSpec, TaskRegistry
from .recovery import RecoveryManager
from .retry import (
    RetryDecision,
    classify_failure,
    decide_retry,
    retry_after_of,
)
from .scheduler import Scheduler, compute_next_run
from .store import SCHEMAS, BackgroundStore
from .types import (
    ACTIVE_STATUSES,
    CLAIMABLE_STATUSES,
    TERMINAL_STATUSES,
    VALID_TRANSITIONS,
    CancelToken,
    DeliveryGuarantee,
    EnqueueResult,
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
    check_transition,
    validate_payload,
)
from .workflows import (
    WorkflowEngine,
    detect_cycle,
    topological_depth,
)
from .workers import WorkerManager

__all__ = [
    # module
    "BackgroundModule", "SERVICE_NAME",
    # config
    "BackgroundConfig", "BackgroundConfigError",
    # errors
    "BackgroundError", "BackgroundUnavailableError",
    "CancellationError", "DuplicateTaskError",
    "HandlerAlreadyRegisteredError", "HandlerNotRegisteredError",
    "InvalidTransitionError", "OutboxError", "QueueError",
    "QueueFullError", "QueueNotFoundError", "QueuePausedError",
    "RecoveryError", "RetryExhaustedError", "ScheduleError",
    "ScheduleNotFoundError", "StaleLeaseError", "TaskStateError",
    "TaskTimeoutError", "TaskValidationError", "WorkerCapacityError",
    "WorkerError", "WorkflowCycleError", "WorkflowError",
    "WorkflowLimitError", "WorkflowNotFoundError",
    # types / state machine
    "TaskStatus", "Priority", "FailureCategory", "SideEffect",
    "MissedRunPolicy", "FailurePolicy", "ScheduleState",
    "ScheduleKind", "QueueState", "OutboxStatus", "WorkflowStatus",
    "NodeStatus", "DeliveryGuarantee", "RetryPolicy",
    "TimeoutPolicy", "CancelToken", "EnqueueResult",
    "VALID_TRANSITIONS", "TERMINAL_STATUSES",
    "CLAIMABLE_STATUSES", "ACTIVE_STATUSES",
    "check_transition", "validate_payload",
    # models
    "BackgroundTask", "TaskAttempt", "TaskTransition", "QueueDef",
    "WorkerRecord", "ScheduleDef", "ScheduleRun", "WorkflowDef",
    "WorkflowNode", "OutboxRecord", "DeadLetter", "EventRoute",
    "RecoveryReport", "new_id", "content_hash", "utcnow_iso",
    # components
    "TaskRegistry", "TaskHandlerSpec", "TaskContext",
    "QueueManager", "TaskExecutor", "ExecutionOutcome",
    "WorkerManager", "Scheduler", "compute_next_run",
    "WorkflowEngine", "detect_cycle", "topological_depth",
    "OutboxManager", "RecoveryManager", "BackgroundMonitor",
    "Metrics", "BackgroundStore", "SCHEMAS",
    # retry
    "classify_failure", "decide_retry", "RetryDecision",
    "retry_after_of",
]

__version__ = "1.7.0"
