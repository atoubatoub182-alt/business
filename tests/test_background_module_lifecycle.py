"""Phase 1.7 — background module lifecycle, config and wiring."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from background_utils import (  # noqa: E402
    make_background_engine,
    make_unit_stack,
    wait_task,
    wait_for,
)

from omar_background import (  # noqa: E402
    BackgroundConfig,
    BackgroundConfigError,
    BackgroundModule,
    BackgroundUnavailableError,
    HandlerNotRegisteredError,
    InvalidTransitionError,
    Priority,
    TaskStatus,
    check_transition,
)
from omar_core import CoreEngine, CoreState  # noqa: E402
from omar_core.health import HealthStatus  # noqa: E402
from omar_data import DataInfrastructureModule  # noqa: E402


# ---------------------------------------------------------------------------
# metadata & capabilities
# ---------------------------------------------------------------------------

def test_metadata_declares_capabilities_and_data_dependency():
    meta = BackgroundModule.metadata
    assert meta.id == "background"
    assert meta.critical is False
    caps = set(meta.capabilities)
    assert {"background.tasks:submit", "background.queues:admit",
            "background.scheduling:run",
            "background.workflows:advance",
            "background.outbox:deliver",
            "background.recovery:run",
            "background.monitoring:report",
            "background.adapters:register"} <= caps
    deps = {d.name: d for d in meta.dependencies}
    assert "data.infrastructure" in deps
    assert deps["data.infrastructure"].required is True


def test_capability_regexes_valid():
    import re
    pat = re.compile(r"^[a-z]+\.[a-z_]+:[a-z_]+$")
    for cap in BackgroundModule.metadata.capabilities:
        assert pat.match(cap), cap


# ---------------------------------------------------------------------------
# engine boot / services / shutdown
# ---------------------------------------------------------------------------

def test_engine_boot_registers_services(tmp_path):
    engine, mod = make_background_engine(tmp_path, start=False)
    engine.start()
    try:
        assert engine.state is CoreState.RUNNING
        for name in ("background.engine", "background.registry",
                     "background.queues", "background.scheduler",
                     "background.workflows", "background.outbox",
                     "background.monitor", "background.workers"):
            assert engine.get_service(name) is not None
        facade = engine.get_service("background.engine")
        assert facade is not None
        assert facade.submit is not None   # delegates to the module
        assert mod.submit is not None
    finally:
        engine.stop()


def test_activate_runs_recovery_then_workers(tmp_path):
    engine, mod = make_background_engine(tmp_path, start=False)
    engine.start()
    try:
        # recovery ran during activate (event → monitor counter)
        assert mod._monitor.metrics.recovery_runs >= 1
        assert mod._store.list_audit(action="recovery.completed")
        assert mod._workers.status()["started"] is True
        assert mod._scheduler.status()["running"] is True
        assert mod._outbox.status()["running"] is True
    finally:
        engine.stop()


def test_shutdown_stops_threads_and_is_idempotent(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    assert mod._workers.status()["threads_alive"] >= 1
    engine.stop()
    # DB is closed after data shutdown — assert thread state directly
    assert mod._workers._started is False
    assert mod._workers._threads == []
    assert mod._scheduler._thread is None
    assert mod._outbox._thread is None
    engine.stop()   # second stop must not raise


def test_disabled_config_boots_without_threads(tmp_path):
    engine, mod = make_background_engine(
        tmp_path, module_cfg={"enabled": False})
    try:
        assert engine.state in (CoreState.RUNNING, CoreState.DEGRADED)
        assert mod._workers.status()["started"] is False
        # submission still records durably (queued, not lost)
        mod.register_handler("x.nop", lambda p, c: "ok")
        res = mod.submit("x.nop", {})
        assert res.admitted
        task = mod.get_task(res.task_id)
        assert task.status is TaskStatus.QUEUED
    finally:
        engine.stop()


def test_recovery_report_emitted_after_durable_updates(tmp_path):
    engine, mod = make_background_engine(
        tmp_path,
        with_events=["background.recovery_completed"])
    engine.stop()
    # second engine on same DB: recovery runs again at activate
    from background_utils import FAST
    engine2, mod2 = make_background_engine(
        tmp_path, start=False)
    seen: list[dict] = []
    engine2.events.subscribe(
        "background.recovery_completed",
        lambda e: seen.append(dict(e.payload)))
    engine2.start()
    try:
        assert wait_for(lambda: bool(seen), timeout=5.0), \
            "recovery event missing"
        rep = seen[0]
        assert "interrupted_tasks" in rep and "problems" in rep
        # audit row exists too (durable)
        audits = mod2._store.list_audit(action="recovery.completed")
        assert audits
    finally:
        engine2.stop()


# ---------------------------------------------------------------------------
# config validation
# ---------------------------------------------------------------------------

def test_config_rejects_unknown_keys():
    with pytest.raises(BackgroundConfigError) as ei:
        BackgroundConfig.from_mapping({"nope": 1})
    assert "unknown" in str(ei.value).lower() or \
        ei.value.context.get("unknown") == ["nope"]


def test_config_rejects_bad_values():
    with pytest.raises(BackgroundConfigError):
        BackgroundConfig(worker_count=-1)
    with pytest.raises(BackgroundConfigError):
        BackgroundConfig(global_concurrency=0)
    with pytest.raises(BackgroundConfigError):
        BackgroundConfig(lease_seconds=1.0,
                         heartbeat_interval_seconds=5.0)
    with pytest.raises(BackgroundConfigError):
        BackgroundConfig(missed_run_policy="whenever")
    with pytest.raises(BackgroundConfigError):
        BackgroundConfig(unsafe_interrupt_action="maybe")
    with pytest.raises(BackgroundConfigError):
        BackgroundConfig.from_mapping(
            {"retry": {"max_attempts": 0}})


def test_config_roundtrip_as_dict():
    cfg = BackgroundConfig(worker_count=3)
    data = cfg.as_dict()
    again = BackgroundConfig.from_mapping(data)
    assert again.worker_count == 3


def test_invalid_config_fails_module_but_not_core(tmp_path):
    """Background is optional: bad config fails the module honestly
    while the core keeps running (degraded) — never a silent no-op."""
    cfg = {"modules": {
        "data.infrastructure": {
            "database": {"path": str(tmp_path / "bad.sqlite3")}},
        "background": {"worker_count": 99},
    }}
    engine = CoreEngine(cfg)
    engine.register_module(DataInfrastructureModule())
    mod = BackgroundModule()
    engine.register_module(mod)
    engine.start()
    try:
        assert engine.state is CoreState.DEGRADED
        from omar_core.manager import ModuleState
        info = engine.module_info("background")
        assert info.state is ModuleState.FAILED
        h = mod.health()
        assert h.status is HealthStatus.FAILED
    finally:
        engine.stop()


# ---------------------------------------------------------------------------
# facade validation
# ---------------------------------------------------------------------------

def test_submit_unknown_handler_rejected(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        with pytest.raises(HandlerNotRegisteredError):
            mod.submit("does.not.exist", {})
    finally:
        engine.stop()


def test_payload_schema_enforced_on_submit(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        mod.register_handler(
            "typed.sum", lambda p, c: p["a"] + p["b"],
            payload_schema={"a": "integer", "b": "integer"},
            payload_required=("a", "b"))
        from omar_background import TaskValidationError
        with pytest.raises(TaskValidationError):
            mod.submit("typed.sum", {"a": 1})          # missing b
        with pytest.raises(TaskValidationError):
            mod.submit("typed.sum", {"a": 1, "b": "x"})  # wrong type
        res = mod.submit("typed.sum", {"a": 2, "b": 3})
        task = wait_task(mod, res.task_id)
        assert task.status is TaskStatus.SUCCEEDED
        assert task.result_summary == "5"
    finally:
        engine.stop()


def test_payload_size_cap_enforced(tmp_path):
    engine, mod = make_background_engine(
        tmp_path, module_cfg={"max_payload_bytes": 512})
    try:
        mod.register_handler("big.hold", lambda p, c: "ok")
        from omar_background import TaskValidationError
        with pytest.raises(TaskValidationError):
            mod.submit("big.hold", {"blob": "x" * 4096})
    finally:
        engine.stop()


def test_duplicate_handler_registration_rejected(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        from omar_background import HandlerAlreadyRegisteredError
        mod.register_handler("dup.a", lambda p, c: 1)
        with pytest.raises(HandlerAlreadyRegisteredError):
            mod.register_handler("dup.a", lambda p, c: 2)
    finally:
        engine.stop()


def test_health_failed_when_uninitialized():
    mod = BackgroundModule()
    h = mod.health()
    assert h.status is HealthStatus.FAILED
    assert "not initialized" in h.message


def test_list_and_get_task(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        mod.register_handler("q.one", lambda p, c: None, )
        res = mod.submit("q.one", {})
        got = mod.get_task(res.task_id)
        assert got is not None and got.task_id == res.task_id
        assert mod.get_task("tsk-missing") is None
        listed = mod.list_tasks(limit=10)
        assert any(t.task_id == res.task_id for t in listed)
    finally:
        engine.stop()
