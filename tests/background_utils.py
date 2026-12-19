"""Shared helpers for the Phase 1.7 background test suite.

100% offline: local SQLite under tmp dirs, local storage, in-process
threads, deterministic handlers.  No network, no credentials, no
real AI/provider calls (adapters under test use injected fakes or
raise honest unavailable errors).
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omar_core import CoreEngine  # noqa: E402
from omar_data import DataInfrastructureModule  # noqa: E402
from omar_background import (  # noqa: E402
    BackgroundModule,
    BackgroundConfig,
    TaskStatus,
)

#: fast test defaults — small leases, quick ticks, bounded workers
FAST = {
    "worker_count": 2,
    "heartbeat_interval_seconds": 1.0,
    "lease_seconds": 5.0,
    "tick_interval_seconds": 0.01,
    "scheduler_tick_seconds": 0.05,
    "outbox_poll_seconds": 0.02,
    "aging_seconds": 30.0,
}


def make_background_engine(
    tmp_path: Path,
    *,
    module_cfg: Mapping[str, Any] | None = None,
    start: bool = True,
    with_events: list[str] | None = None,
    extra_modules: tuple[str, ...] = (),
) -> tuple[CoreEngine, BackgroundModule]:
    """Build a running engine with data + background modules.

    ``with_events`` collects topics into that list (subscribe before
    start so activation events are captured).
    """
    cfg_mods: dict[str, Any] = {
        "data.infrastructure": {
            "database": {"path": str(tmp_path / "background.sqlite3")},
            "storage": {"root": str(tmp_path / "storage")},
            "backup": {"dir": str(tmp_path / "backups")},
        },
        "background": {**FAST, **dict(module_cfg or {})},
    }
    if "evidence" in extra_modules:
        from omar_evidence import EvidenceTruthModule
        cfg_mods["evidence.truth"] = {}
    if "memory" in extra_modules:
        from omar_memory import MemoryKnowledgeModule
        cfg_mods["memory.knowledge"] = {}
        # memory requires evidence (module dependency)
        if "evidence" not in extra_modules:
            cfg_mods.setdefault("evidence.truth", {})
    if "acquire" in extra_modules:
        from omar_acquire import DataAcquisitionModule
        cfg_mods["data.acquisition"] = {}
    cfg = {"modules": cfg_mods}

    engine = CoreEngine(cfg)
    engine.register_module(DataInfrastructureModule())
    if "evidence" in extra_modules:
        from omar_evidence import EvidenceTruthModule
        engine.register_module(EvidenceTruthModule())
    if "memory" in extra_modules:
        if "evidence" not in extra_modules:
            from omar_evidence import EvidenceTruthModule
            engine.register_module(EvidenceTruthModule())
        from omar_memory import MemoryKnowledgeModule
        engine.register_module(MemoryKnowledgeModule())
    if "acquire" in extra_modules:
        from omar_acquire import DataAcquisitionModule
        engine.register_module(DataAcquisitionModule())
    mod = BackgroundModule()
    engine.register_module(mod)
    if with_events is not None:
        for topic in with_events:
            engine.events.subscribe(topic, _collector(topic, with_events))
    if start:
        engine.start()
    return engine, mod


def _collector(topic: str, sink: list[str]):
    def handler(event):
        sink.append(topic)
    return handler


def subscribe(engine: CoreEngine, topics: list[str]
              ) -> list[dict[str, Any]]:
    """Collect payloads of the given topics (subscribe before start)."""
    seen: list[dict[str, Any]] = []

    def make_handler(topic: str):
        def handler(event):
            seen.append({"topic": topic, **dict(event.payload)})
        return handler

    for topic in topics:
        engine.events.subscribe(topic, make_handler(topic))
    return seen


def wait_for(predicate: Callable[[], bool], *, timeout: float = 10.0,
             interval: float = 0.02) -> bool:
    """Poll a predicate with a hard bound (no unbounded loops)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def wait_task(mod: BackgroundModule, task_id: str,
              *, statuses: tuple[TaskStatus, ...] = (
                  TaskStatus.SUCCEEDED, TaskStatus.FAILED,
                  TaskStatus.DEAD_LETTERED, TaskStatus.CANCELLED,
                  TaskStatus.TIMED_OUT),
              timeout: float = 10.0) -> Any:
    """Block until the task reaches one of ``statuses``."""
    ok = wait_for(
        lambda: (t := mod.get_task(task_id)) is not None
        and t.status in statuses,
        timeout=timeout)
    task = mod.get_task(task_id)
    assert ok, (f"task {task_id} stuck in "
                f"{task.status.value if task else 'missing'} "
                f"after {timeout}s")
    return task


def make_unit_stack(tmp_path: Path, *, cfg: Mapping[str, Any] | None = None
                    ) -> dict[str, Any]:
    """Component-level stack (no CoreEngine) for unit tests."""
    from omar_data import SqliteEngine
    from omar_data.module import DataInfrastructureModule
    from omar_background import (
        BackgroundStore, QueueManager, TaskRegistry, TaskExecutor,
        WorkerManager, Scheduler, WorkflowEngine, OutboxManager,
        RecoveryManager, BackgroundMonitor,
    )
    config = BackgroundConfig(**{**FAST, **dict(cfg or {})})
    eng = SqliteEngine(str(tmp_path / "unit.sqlite3"))
    factory = _Factory(eng)
    store = BackgroundStore(factory, namespace=config.namespace,
                            engine=eng)
    store.ensure_schemas()
    events: list[tuple[str, dict]] = []
    monitor = BackgroundMonitor(store)

    def emit(topic: str, payload: Mapping[str, Any]) -> None:
        events.append((topic, dict(payload)))
        monitor.on_event(topic, payload)

    registry = TaskRegistry()
    queues = QueueManager(store, emit=emit,
                          default_capacity=config.default_queue_capacity,
                          max_payload_bytes=config.max_payload_bytes,
                          max_pending_tasks=config.max_pending_tasks)
    queues.ensure_default_queues()
    outbox = OutboxManager(store, batch_size=config.outbox_batch_size,
                           poll_seconds=config.outbox_poll_seconds,
                           max_attempts=config.outbox_max_attempts,
                           emit=emit)
    outbox.allow_busless()
    wf_holder: dict[str, Any] = {}

    def on_terminal(task) -> None:
        wf = wf_holder.get("workflows")
        if wf is not None and getattr(task, "workflow_id", None):
            wf.on_task_terminal(task)

    executor = TaskExecutor(store, registry, emit=emit,
                            inline_result_limit=
                            config.max_result_inline_bytes,
                            on_terminal=on_terminal)
    workers = WorkerManager(store, queues, executor,
                            worker_count=config.worker_count,
                            global_concurrency=config.global_concurrency,
                            per_type_concurrency=
                            config.per_type_concurrency,
                            lease_seconds=config.lease_seconds,
                            heartbeat_interval=
                            config.heartbeat_interval_seconds,
                            tick_interval=config.tick_interval_seconds,
                            aging_seconds=config.aging_seconds,
                            aging_max_boost=config.aging_max_boost,
                            emit=emit)
    scheduler = Scheduler(store, enqueue=queues.enqueue,
                          tick_seconds=config.scheduler_tick_seconds,
                          emit=emit)
    workflows = WorkflowEngine(store, enqueue=queues.enqueue,
                               max_nodes=config.max_workflow_nodes,
                               max_depth=config.max_workflow_depth,
                               max_fan_out=config.max_fan_out,
                               emit=emit)
    wf_holder["workflows"] = workflows
    workflows.set_cancel_hook(
        lambda tid: store.request_cancel(tid))
    recovery = RecoveryManager(store, scheduler=scheduler,
                               workflows=workflows, outbox=outbox,
                               emit=emit,
                               unsafe_action=
                               config.unsafe_interrupt_action)
    monitor._workers = workers      # noqa: SLF001
    monitor._queues = queues       # noqa: SLF001
    monitor._scheduler = scheduler  # noqa: SLF001
    monitor._workflows = workflows  # noqa: SLF001
    monitor._outbox = outbox        # noqa: SLF001
    monitor._recovery = recovery    # noqa: SLF001
    return {
        "config": config, "engine": eng, "store": store,
        "registry": registry, "queues": queues,
        "executor": executor, "workers": workers,
        "scheduler": scheduler, "workflows": workflows,
        "outbox": outbox, "recovery": recovery,
        "monitor": monitor, "events": events,
    }


class _Factory:
    """Minimal RepositoryFactory stand-in for component tests."""

    def __init__(self, engine: Any) -> None:
        self._engine = engine

    def create(self, schema, *, namespace: str = "default"):
        from omar_data.repository import Repository
        from omar_data.schema import SchemaRegistry
        reg = SchemaRegistry(self._engine)
        reg.register(schema)
        reg.apply()
        return Repository(self._engine, schema, namespace=namespace)


def register_fast_handlers(registry: Any,
                           **handlers: Callable[..., Any]) -> None:
    """Register simple deterministic test handlers."""
    for name, fn in handlers.items():
        task_type = name.replace("__", ".")
        registry.register_handler(task_type, fn)
