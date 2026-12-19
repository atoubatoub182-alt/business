"""Background execution engine — module wiring and public facade.

Startup order (documented): resolve data services → ensure schemas →
register handlers/adapters → run crash recovery → start workers,
scheduler and outbox dispatcher.  Shutdown reverses it: stop intake,
drain in-flight (bounded), release resources.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Mapping, Sequence

from omar_core.events import Event, EventBus
from omar_core.health import HealthStatus
from omar_core.module import (
    DependencyKind,
    DependencySpec,
    Module,
    ModuleContext,
    ModuleHealth,
    ModuleMetadata,
)
from omar_core.registry import ServiceLifetime

from .adapters import register_adapters
from .config import BackgroundConfig
from .errors import (
    BackgroundError,
    BackgroundUnavailableError,
    HandlerNotRegisteredError,
    TaskValidationError,
)
from .executor import TaskExecutor
from .models import (
    BackgroundTask,
    DeadLetter,
    content_hash,
    epoch_of,
    new_id,
    utcnow_iso,
)
from .monitor import BackgroundMonitor
from .outbox import OutboxManager
from .queues import QueueManager
from .registry import TaskRegistry
from .recovery import RecoveryManager as _RecoveryManager
from .scheduler import Scheduler
from .store import BackgroundStore
from .types import (
    EnqueueResult,
    MissedRunPolicy,
    Priority,
    RetryPolicy,
    ScheduleKind,
    SideEffect,
    TaskStatus,
    TimeoutPolicy,
)
from .workflows import WorkflowEngine
from .workers import WorkerManager

SERVICE_NAME = "background.engine"


class BackgroundModule(Module):
    """Persistent task/queue/scheduling/workflow execution."""

    metadata = ModuleMetadata(
        id="background",
        name="Background Execution Infrastructure",
        version="1.7.0",
        critical=False,
        capabilities=(
            "background.tasks:submit",
            "background.queues:admit",
            "background.scheduling:run",
            "background.workflows:advance",
            "background.outbox:deliver",
            "background.recovery:run",
            "background.monitoring:report",
            "background.adapters:register",
            "background.cancellation:request",
        ),
        tags=("background", "tasks", "phase-1.7"),
        description=(
            "Reliable, persistent, observable background execution: "
            "tasks, queues, workers, scheduling, workflows, outbox, "
            "recovery and monitoring — built exclusively on omar_data "
            "persistence."
        ),
        dependencies=(
            DependencySpec(
                name="data.infrastructure",
                kind=DependencyKind.MODULE, required=True,
                reason="background persists exclusively via omar_data "
                       "(no second engine)"),
        ),
    )

    def __init__(self) -> None:
        self._context: ModuleContext | None = None
        self._config: BackgroundConfig | None = None
        self._bus: EventBus | None = None
        self._store: BackgroundStore | None = None
        self._registry: TaskRegistry | None = None
        self._queues: QueueManager | None = None
        self._executor: TaskExecutor | None = None
        self._workers: WorkerManager | None = None
        self._scheduler: Scheduler | None = None
        self._workflows: WorkflowEngine | None = None
        self._outbox: OutboxManager | None = None
        self._recovery: _RecoveryManager | None = None
        self._monitor: BackgroundMonitor | None = None
        self._initialized = False
        self._init_error: str | None = None
        self._lock = threading.RLock()
        self._unsubscribe: list[Callable[[], None]] = []

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def initialize(self, context: ModuleContext) -> None:
        with self._lock:
            self._context = context
            try:
                self._build(context)
                self._initialized = True
                self._init_error = None
            except Exception as exc:  # noqa: BLE001 — surfaced via health
                self._initialized = False
                self._init_error = f"{type(exc).__name__}: {exc}"
                raise

    def _build(self, context: ModuleContext) -> None:
        cfg = BackgroundConfig.from_mapping(
            dict(context.config or {}))
        self._config = cfg

        repository = context.resolve("data.repository")
        engine = context.try_resolve("data.database")
        if engine is None:
            raise BackgroundUnavailableError(
                "data.database unavailable — atomic claims require "
                "the shared engine")

        # durable events flow through the outbox; the outbox
        # dispatcher publishes onto the core bus via context.emit
        class _BusAdapter:
            def __init__(self, emit: Callable[..., Any]) -> None:
                self._emit = emit

            def publish(self, topic: str,
                        payload: Mapping[str, Any]) -> Any:
                return self._emit(topic, dict(payload))

        self._bus = _BusAdapter(context.emit)

        def emit(topic: str, payload: Mapping[str, Any]) -> None:
            self._on_emit(topic, payload)

        self._store = BackgroundStore(
            repository, namespace=cfg.namespace, engine=engine,
            emit=emit)
        self._store.ensure_schemas()

        self._registry = TaskRegistry()
        register_adapters(self._registry)

        self._queues = QueueManager(
            self._store, default_capacity=cfg.default_queue_capacity,
            max_payload_bytes=cfg.max_payload_bytes,
            max_pending_tasks=cfg.max_pending_tasks, emit=emit)
        self._queues.ensure_default_queues()

        self._monitor = BackgroundMonitor(self._store)
        self._outbox = OutboxManager(
            self._store, bus=self._bus, batch_size=cfg.outbox_batch_size,
            poll_seconds=cfg.outbox_poll_seconds,
            max_attempts=cfg.outbox_max_attempts, emit=emit)
        # real engine always has context.emit → bus bound

        services = _LazyServices(context)
        self._executor = TaskExecutor(
            self._store, self._registry, services=services,
            inline_result_limit=cfg.max_result_inline_bytes,
            storage=context.try_resolve("data.storage"),
            on_terminal=self._on_task_terminal, emit=emit)

        self._workers = WorkerManager(
            self._store, self._queues, self._executor,
            worker_count=cfg.worker_count,
            global_concurrency=cfg.global_concurrency,
            per_type_concurrency=cfg.per_type_concurrency,
            lease_seconds=cfg.lease_seconds,
            heartbeat_interval=cfg.heartbeat_interval_seconds,
            tick_interval=cfg.tick_interval_seconds,
            aging_seconds=cfg.aging_seconds,
            aging_max_boost=cfg.aging_max_boost, emit=emit)

        self._scheduler = Scheduler(
            self._store, enqueue=self._enqueue_validated,
            default_policy=MissedRunPolicy(cfg.missed_run_policy),
            max_catchup=cfg.max_catchup,
            tick_seconds=cfg.scheduler_tick_seconds, emit=emit)

        self._workflows = WorkflowEngine(
            self._store, enqueue=self._enqueue_validated,
            max_nodes=cfg.max_workflow_nodes,
            max_depth=cfg.max_workflow_depth,
            max_fan_out=cfg.max_fan_out, emit=emit)
        self._workflows.set_cancel_hook(self.cancel_task)
        self._scheduler.set_notify(self._workers.notify)

        self._recovery = _RecoveryManager(
            self._store, scheduler=self._scheduler,
            workflows=self._workflows, outbox=self._outbox,
            emit=emit, unsafe_action=cfg.unsafe_interrupt_action)

        # monitor wired to component status providers
        self._monitor._workers = self._workers      # noqa: SLF001
        self._monitor._queues = self._queues       # noqa: SLF001
        self._monitor._scheduler = self._scheduler  # noqa: SLF001
        self._monitor._workflows = self._workflows  # noqa: SLF001
        self._monitor._outbox = self._outbox        # noqa: SLF001
        self._monitor._recovery = self._recovery    # noqa: SLF001

        # wildcard route: external events → registered route handlers
        unsub = context.subscribe("*", self._on_bus_event)
        self._unsubscribe.append(unsub)

        # services — facade (registry cleanup calls no-arg
        # close()/shutdown(); the module instance must never be a
        # service value because its shutdown(reason) needs an arg)
        context.register(
            SERVICE_NAME, lambda: BackgroundEngineFacade(self),
            lifetime=ServiceLifetime.SINGLETON,
            interface=BackgroundEngineFacade)
        context.register(
            "background.registry", lambda: self._registry,
            lifetime=ServiceLifetime.SINGLETON,
            interface=TaskRegistry)
        context.register(
            "background.queues", lambda: self._queues,
            lifetime=ServiceLifetime.SINGLETON,
            interface=QueueManager)
        context.register(
            "background.scheduler", lambda: self._scheduler,
            lifetime=ServiceLifetime.SINGLETON,
            interface=Scheduler)
        context.register(
            "background.workflows", lambda: self._workflows,
            lifetime=ServiceLifetime.SINGLETON,
            interface=WorkflowEngine)
        context.register(
            "background.outbox", lambda: self._outbox,
            lifetime=ServiceLifetime.SINGLETON,
            interface=OutboxManager)
        context.register(
            "background.monitor", lambda: self._monitor,
            lifetime=ServiceLifetime.SINGLETON,
            interface=BackgroundMonitor)
        context.register(
            "background.workers", lambda: self._workers,
            lifetime=ServiceLifetime.SINGLETON,
            interface=WorkerManager)

    def activate(self) -> None:
        if not self._initialized or self._store is None:
            raise BackgroundError(
                f"cannot activate: {self._init_error or 'not built'}")
        assert self._config is not None
        # crash recovery BEFORE any new work starts
        if self._config.auto_recovery and self._recovery is not None:
            self._recovery.run()
        if not self._config.enabled:
            return
        self._workers.start()   # type: ignore[union-attr]
        self._scheduler.start()  # type: ignore[union-attr]
        self._outbox.start()    # type: ignore[union-attr]

    def suspend(self, reason: str) -> None:
        if self._workers is not None:
            self._workers.pause_all()

    def resume(self) -> None:
        if self._workers is not None:
            self._workers.resume_all()

    def shutdown(self, reason: str) -> None:
        with self._lock:
            # order: stop intake → stop scheduling → drain outbox →
            # stop workers (bounded grace) → unsubscribe
            if self._scheduler is not None:
                self._scheduler.stop()
            if self._outbox is not None:
                try:
                    self._outbox.drain_once()
                except Exception:  # noqa: BLE001 — best effort
                    pass
                self._outbox.stop()
            if self._workers is not None:
                self._workers.stop()
            for unsub in self._unsubscribe:
                try:
                    unsub()
                except Exception:  # noqa: BLE001
                    pass
            self._unsubscribe = []
            self._initialized = False

    def health(self) -> ModuleHealth:
        if not self._initialized or self._monitor is None:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error or "not initialized",
                details={"initialized": False})
        try:
            return self._monitor.health()
        except Exception as exc:  # noqa: BLE001 — honest failure
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=f"health check failed: {exc}"[:300],
                details={"initialized": True})

    # ------------------------------------------------------------------
    # emit / outbox / routes
    # ------------------------------------------------------------------
    def _on_emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        """All engine events: durable outbox row + monitor hook."""
        if self._monitor is not None:
            try:
                self._monitor.on_event(topic, payload)
            except Exception:  # noqa: BLE001 — never break the action
                pass
        if self._outbox is not None:
            try:
                self._outbox.publish(topic, payload,
                                     source="background")
            except Exception:  # noqa: BLE001
                pass

    def _on_task_terminal(self, task: BackgroundTask) -> None:
        if self._workflows is not None and task.workflow_id:
            try:
                self._workflows.on_task_terminal(task)
            except Exception:  # noqa: BLE001 — isolation
                pass

    def _on_bus_event(self, event: Any) -> None:
        """Wildcard bus subscription → execute configured routes."""
        if self._store is None or self._queues is None:
            return
        try:
            topic = getattr(event, "topic", "") or ""
            if topic.startswith("background."):
                return    # never re-route our own events (loop guard)
            payload = dict(getattr(event, "payload", {}) or {})
            routes = self._store.list_routes()
            for r in routes:
                if not r.get("enabled"):
                    continue
                import fnmatch
                if not fnmatch.fnmatch(topic, r["topic_pattern"]):
                    continue
                data = payload
                path = r.get("payload_path") or ""
                if path:
                    cur: Any = payload
                    for part in str(path).split("."):
                        cur = (cur.get(part)
                               if isinstance(cur, Mapping) else None)
                    if cur is None:
                        continue
                    data = cur if isinstance(cur, Mapping) else {
                        "value": cur}
                # effectively-once by identity: explicit event id
                # when present, else content hash (documented in
                # docs/background/event-routes.md)
                evt_id = (payload.get("event_id")
                          or payload.get("id")
                          or getattr(event, "sequence", None))
                key = (f"route:{r['route_id']}:{topic}:"
                       f"{evt_id if evt_id is not None else content_hash(data)}")
                self._queues.enqueue(
                    r["task_type"], dict(data),
                    idempotency_key=key,
                    correlation_id=payload.get("correlation_id"),
                    execution_metadata={"route_id": r["route_id"],
                                        "source_topic": topic})
        except Exception:  # noqa: BLE001 — routing never breaks the bus
            pass

    # ------------------------------------------------------------------
    # facade — tasks
    # ------------------------------------------------------------------
    def _require_ready(self) -> tuple[BackgroundConfig, QueueManager,
                                      TaskRegistry]:
        if not self._initialized or self._config is None or \
                self._queues is None or self._registry is None:
            raise BackgroundUnavailableError(
                f"background engine not ready: "
                f"{self._init_error or 'uninitialized'}")
        return self._config, self._queues, self._registry

    def _enqueue_validated(self, task_type: str,
                           payload: Mapping[str, Any] | None = None,
                           **kwargs: Any) -> EnqueueResult:
        """Queue admission + registered-handler validation."""
        _, queues, registry = self._require_ready()
        if not registry.has(task_type):
            raise HandlerNotRegisteredError(
                f"no registered handler for {task_type!r}",
                context={"task_type": task_type,
                         "registered": registry.types()})
        spec = registry.get(task_type)
        kwargs.setdefault("handler_version", spec.version)
        kwargs.setdefault("side_effect", spec.side_effect)
        if kwargs.get("retry_policy") is None and spec.retry_policy:
            kwargs["retry_policy"] = spec.retry_policy
        if kwargs.get("timeout_seconds") is None and spec.timeout:
            kwargs["timeout_seconds"] = spec.timeout.execution_seconds
        max_bytes = min(
            int(kwargs.pop("max_payload_bytes",
                           self._config.max_payload_bytes
                           if self._config else 65536)),
            self._config.max_payload_bytes if self._config else 65536)
        data = registry.validate_payload(
            task_type, dict(payload or {}), version=spec.version,
            max_bytes=max_bytes)
        result = queues.enqueue(task_type, data, **kwargs)
        if result.admitted and not result.duplicate:
            if self._workers is not None:
                self._workers.notify()
        return result

    def submit(self, task_type: str,
               payload: Mapping[str, Any] | None = None,
               **kwargs: Any) -> EnqueueResult:
        """Validate + enqueue (explicit admission result)."""
        return self._enqueue_validated(task_type, payload, **kwargs)

    def get_task(self, task_id: str) -> BackgroundTask | None:
        self._require_ready()
        assert self._store is not None
        return self._store.get_task(task_id)

    def list_tasks(self, **filters: Any) -> list[BackgroundTask]:
        self._require_ready()
        assert self._store is not None
        return self._store.list_tasks(**filters)

    def get_result(self, task_id: str) -> dict[str, Any] | None:
        self._require_ready()
        assert self._store is not None
        task = self._store.get_task(task_id)
        if task is None:
            return None
        row = self._store.get_result(task_id)
        return {"task_id": task_id, "status": task.status.value,
                "result_ref": task.result_ref,
                "result": row, "error": task.error_message}

    def cancel_task(self, task_id: str) -> str:
        self._require_ready()
        assert self._store is not None and self._workers is not None
        task = self._store.get_task(task_id)
        if task is None:
            raise BackgroundError(f"task not found: {task_id}")
        if task.status in (TaskStatus.CLAIMED, TaskStatus.RUNNING):
            return self._workers.cancel_task(task_id)
        updated = self._store.request_cancel(task_id)
        return updated.status.value

    def retry_task(self, task_id: str) -> EnqueueResult:
        """Manual retry of a terminal-failed task (audited)."""
        _, queues, registry = self._require_ready()
        assert self._store is not None
        task = self._store.get_task(task_id)
        if task is None:
            raise BackgroundError(f"task not found: {task_id}")
        if task.status not in (TaskStatus.FAILED,
                               TaskStatus.TIMED_OUT,
                               TaskStatus.DEAD_LETTERED):
            raise TaskValidationError(
                f"cannot retry task in status {task.status.value}")
        if not registry.has(task.task_type):
            raise HandlerNotRegisteredError(
                f"no registered handler for {task.task_type!r}")
        self._store.transition(
            task_id, TaskStatus.QUEUED, actor="api",
            reason="manual retry",
            fields={"error_category": None, "error_message": None,
                    "completed_at": None, "attempt_count": 0,
                    "next_retry_at": None, "next_retry_epoch": None})
        self._store.add_audit("task.manual_retry",
                              object_type="task", object_id=task_id,
                              actor="api")
        if self._workers is not None:
            self._workers.notify()
        return EnqueueResult(admitted=True, task_id=task_id,
                             code="requeued", reason="manual retry")

    # ------------------------------------------------------------------
    # facade — queues / schedules / workflows / system
    # ------------------------------------------------------------------
    def create_queue(self, queue_id: str, **kwargs: Any) -> Any:
        _, queues, _ = self._require_ready()
        return queues.create_queue(queue_id, **kwargs)

    def pause_queue(self, queue_id: str) -> Any:
        _, queues, _ = self._require_ready()
        return queues.pause_queue(queue_id)

    def resume_queue(self, queue_id: str) -> Any:
        _, queues, _ = self._require_ready()
        return queues.resume_queue(queue_id)

    def drain_queue(self, queue_id: str) -> dict[str, Any]:
        _, queues, _ = self._require_ready()
        return queues.drain_queue(queue_id)

    def create_schedule(self, name: str, task_type: str,
                        kind: ScheduleKind | str,
                        **kwargs: Any) -> Any:
        self._require_ready()
        assert self._scheduler is not None
        if not self._registry.has(task_type):   # type: ignore[union-attr]
            raise HandlerNotRegisteredError(
                f"no registered handler for {task_type!r}")
        return self._scheduler.create(name, task_type, kind, **kwargs)

    def pause_schedule(self, schedule_id: str) -> Any:
        self._require_ready()
        assert self._scheduler is not None
        return self._scheduler.pause(schedule_id)

    def resume_schedule(self, schedule_id: str) -> Any:
        self._require_ready()
        assert self._scheduler is not None
        return self._scheduler.resume(schedule_id)

    def remove_schedule(self, schedule_id: str) -> bool:
        self._require_ready()
        assert self._scheduler is not None
        return self._scheduler.remove(schedule_id)

    def start_workflow(self, workflow_type: str,
                       nodes: Sequence[Mapping[str, Any]],
                       **kwargs: Any) -> dict[str, Any]:
        self._require_ready()
        assert self._workflows is not None and self._registry is not None
        for n in nodes:
            tt = n.get("task_type") if isinstance(n, Mapping) else None
            if not tt or not self._registry.has(str(tt)):
                raise HandlerNotRegisteredError(
                    f"workflow node task_type not registered: {tt!r}")
        return self._workflows.start(workflow_type, nodes, **kwargs)

    def get_workflow(self, workflow_id: str) -> dict[str, Any]:
        self._require_ready()
        assert self._workflows is not None
        return self._workflows.get(workflow_id)

    def cancel_workflow(self, workflow_id: str) -> dict[str, Any]:
        self._require_ready()
        assert self._workflows is not None
        return self._workflows.cancel(workflow_id)

    def run_recovery(self) -> dict[str, Any]:
        self._require_ready()
        assert self._recovery is not None
        return self._recovery.run().as_dict()

    def snapshot(self) -> dict[str, Any]:
        self._require_ready()
        assert self._monitor is not None
        return self._monitor.snapshot()

    def register_handler(self, task_type: str, handler: Callable[..., Any],
                         **kwargs: Any) -> Any:
        self._require_ready()
        assert self._registry is not None
        return self._registry.register_handler(task_type, handler,
                                               **kwargs)

    def add_route(self, topic_pattern: str, task_type: str, **kwargs: Any
                  ) -> dict[str, Any]:
        """Register an event→task route (bounded, idempotent)."""
        self._require_ready()
        assert self._store is not None and self._registry is not None
        if not self._registry.has(task_type):
            raise HandlerNotRegisteredError(
                f"no registered handler for {task_type!r}")
        from .models import EventRoute
        route = EventRoute.create(topic_pattern, task_type, **kwargs)
        self._store.upsert_route({
            "route_id": route.route_id,
            "topic_pattern": route.topic_pattern,
            "task_type": route.task_type, "enabled": 1,
            "payload_path": route.payload_path,
            "guarantee": route.guarantee.value,
            "created_at": route.created_at, "version": 1})
        self._store.add_audit("route.added", object_type="route",
                              object_id=route.route_id,
                              detail={"topic": topic_pattern,
                                      "task_type": task_type})
        return {"route_id": route.route_id,
                "topic_pattern": route.topic_pattern,
                "task_type": route.task_type}

    def remove_route(self, route_id: str) -> bool:
        self._require_ready()
        assert self._store is not None
        return self._store.remove_route(route_id)

    def list_routes(self) -> list[dict[str, Any]]:
        self._require_ready()
        assert self._store is not None
        return self._store.list_routes()


class _LazyServices:
    """Service mapping resolved on access (module init order safe).

    Adapters run AFTER startup — services registered by modules that
    initialize after ``background`` must still resolve at execution
    time.  Missing services return ``None`` via ``get`` so adapters
    fail honestly with :class:`BackgroundUnavailableError`.
    """

    _NAMES = (
        "data.database", "data.storage",
        "acquisition.engine", "acquisition.pipeline",
        "claims.verifier", "claims.registry",
        "evidence.registry", "evidence.confidence",
        "memory.ingestion", "memory.retention",
        "memory.lexical_search",
        "ai.inference", "ai.budget",
    )

    def __init__(self, context: ModuleContext) -> None:
        self._context = context

    def __getitem__(self, name: str) -> Any:
        # any service name may be requested (adapters own their
        # contracts); _NAMES only bounds iteration/enumeration
        value = self._context.try_resolve(name)
        if value is None:
            raise KeyError(name)
        return value

    def get(self, name: str, default: Any = None) -> Any:
        try:
            return self[name]
        except KeyError:
            return default

    def __iter__(self):
        return iter(n for n in self._NAMES
                    if self.get(n) is not None)

    def __len__(self) -> int:
        return sum(1 for _ in self)

    def items(self):
        return [(n, self[n]) for n in list(self)]

    def keys(self):
        return list(self)


class BackgroundEngineFacade:
    """Service-level view of the engine (safe for registry cleanup).

    Delegates the public API to the module; ``close``/``shutdown``
    are no-arg no-ops — module lifecycle is owned by the module
    manager, never by service cleanup.
    """

    def __init__(self, module: BackgroundModule) -> None:
        self._module = module

    def __getattr__(self, item: str) -> Any:
        if item in ("close", "shutdown"):
            raise AttributeError(item)
        return getattr(self._module, item)

    def close(self) -> None:
        """Registry cleanup hook — no-op (see class docstring)."""

    def shutdown(self) -> None:
        """Registry cleanup hook — no-op (see class docstring)."""


__all__ = ["BackgroundModule", "BackgroundEngineFacade", "SERVICE_NAME"]
