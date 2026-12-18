"""Central Core Engine tests: startup, shutdown, recovery, observability."""

import pytest

from omar_core import (
    Config,
    CoreEngine,
    CoreState,
    DependencySpec,
    HealthStatus,
    ModuleState,
)
from omar_core.errors import (
    CoreInitializationError,
    CoreShutdownError,
    CoreStateError,
    InvalidTransitionError,
    ServiceValidationError,
)

from conftest import failing_module, scripted_module


class TestInitialState:
    def test_created_state(self, engine_factory):
        engine = engine_factory()
        assert engine.state is CoreState.CREATED
        assert engine.api_version == "1.0.0"

    def test_stop_before_start(self, engine_factory):
        engine = engine_factory()
        engine.stop()
        assert engine.state is CoreState.STOPPED

    def test_stop_twice_idempotent(self, engine_factory):
        engine = engine_factory()
        engine.stop()
        engine.stop()  # no-op, no exception
        assert engine.state is CoreState.STOPPED

    def test_health_before_start(self, engine_factory):
        engine = engine_factory()
        report = engine.health()
        assert report.component("core").status is HealthStatus.UNKNOWN


class TestStartStop:
    def test_start_reaches_running(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        report = engine.start()
        assert engine.state is CoreState.RUNNING
        assert report.status is HealthStatus.OK
        assert engine.module_state("mod.a") is ModuleState.ACTIVE
        assert engine.uptime >= 0

    def test_start_with_no_modules(self, engine_factory):
        engine = engine_factory()
        engine.start()
        assert engine.state is CoreState.RUNNING

    def test_start_emits_events_in_order(self, engine_factory):
        engine = engine_factory()
        topics = []
        engine.events.subscribe("core.*", lambda e: topics.append(e.topic))
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        # core.created fires during __init__ (before this subscription);
        # the startup sequence must still be ordered.
        assert topics[0] == "core.initializing"
        assert topics.index("core.initializing") < topics.index("core.started")

    def test_start_idempotent_while_running(self, engine_factory):
        engine = engine_factory()
        cls = scripted_module("mod.a")
        engine.register_module(cls())
        engine.start()
        engine.start()
        engine.start()
        inits = [c for c in cls.calls if c[0] == "initialize"]
        assert len(inits) == 1
        assert engine.state is CoreState.RUNNING

    def test_stop_reaches_stopped(self, engine_factory):
        engine = engine_factory()
        cls = scripted_module("mod.a")
        engine.register_module(cls())
        engine.start()
        engine.stop("done")
        assert engine.state is CoreState.STOPPED
        assert engine.module_state("mod.a") is ModuleState.STOPPED
        shuts = [c for c in cls.calls if c[0] == "shutdown"]
        assert len(shuts) == 1

    def test_stop_emits_events(self, engine_factory):
        engine = engine_factory()
        topics = []
        engine.events.subscribe("core.*", lambda e: topics.append(e.topic))
        engine.start()
        engine.stop()
        assert "core.stopping" in topics
        assert "core.stopped" in topics

    def test_start_after_stop_full_restart(self, engine_factory):
        engine = engine_factory()
        cls = scripted_module("mod.a")
        engine.register_module(cls())
        engine.start()
        engine.stop()
        engine.start()
        assert engine.state is CoreState.RUNNING
        inits = [c for c in cls.calls if c[0] == "initialize"]
        assert len(inits) == 2

    def test_restart_helper(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        report = engine.restart()
        assert engine.state is CoreState.RUNNING
        assert report.status is HealthStatus.OK

    def test_start_while_initializing_rejected(self, engine_factory):
        engine = engine_factory()
        seen = {}

        def on_init(inst, ctx):
            try:
                engine.start()
            except CoreStateError as exc:
                seen["error"] = exc

        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.start()
        assert isinstance(seen.get("error"), CoreStateError)
        assert engine.state is CoreState.RUNNING

    def test_stop_while_initializing_rejected(self, engine_factory):
        engine = engine_factory()
        seen = {}

        def on_init(inst, ctx):
            try:
                engine.stop()
            except CoreStateError as exc:
                seen["error"] = exc

        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.start()
        assert isinstance(seen.get("error"), CoreStateError)
        assert engine.state is CoreState.RUNNING  # module kept running


class TestDegradedStartup:
    def test_optional_failure_degrades(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.good"))
        engine.register_module(failing_module("mod.bad"))
        report = engine.start()
        assert engine.state is CoreState.DEGRADED
        assert report.status is HealthStatus.DEGRADED
        assert engine.module_state("mod.good") is ModuleState.ACTIVE
        assert engine.module_state("mod.bad") is ModuleState.FAILED

    def test_degraded_emits_event(self, engine_factory):
        engine = engine_factory()
        payloads = []
        engine.events.subscribe("core.degraded", payloads.append)
        engine.register_module(scripted_module("mod.good"))
        engine.register_module(failing_module("mod.bad"))
        engine.start()
        assert len(payloads) == 1
        assert payloads[0].get("failed_modules") == ["mod.bad"]

    def test_degraded_health_component(self, engine_factory):
        engine = engine_factory()
        engine.register_module(failing_module("mod.bad"))
        engine.start()
        report = engine.health()
        bad = report.component("module.mod.bad")
        assert bad.status is HealthStatus.FAILED
        assert "boom" in bad.message


class TestCriticalFailureAndRecovery:
    def test_critical_failure_raises_and_fails(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("aaa.good"))
        engine.register_module(failing_module("mod.crit", critical=True))
        with pytest.raises(CoreInitializationError) as exc:
            engine.start()
        assert exc.value.code == "CORE_INITIALIZATION_FAILED"
        assert exc.value.context["cause_code"] == "MODULE_INITIALIZATION_FAILED"
        assert engine.state is CoreState.FAILED
        # Rolled back to a consistent stoppable state.
        assert engine.module_state("aaa.good") is ModuleState.STOPPED
        assert engine.module_state("mod.crit") is ModuleState.FAILED

    def test_failure_recorded_in_diagnostics(self, engine_factory):
        engine = engine_factory()
        engine.register_module(failing_module("mod.crit", critical=True))
        with pytest.raises(CoreInitializationError):
            engine.start()
        diag = engine.diagnostics()
        assert diag["recent_core_errors"]
        assert diag["recent_core_errors"][-1]["code"] == "CORE_INITIALIZATION_FAILED"

    def test_core_failed_event_emitted(self, engine_factory):
        engine = engine_factory()
        seen = []
        engine.events.subscribe("core.failed", seen.append)
        engine.register_module(failing_module("mod.crit", critical=True))
        with pytest.raises(CoreInitializationError):
            engine.start()
        assert len(seen) == 1

    def test_recovery_after_fixing_module(self, engine_factory):
        engine = engine_factory()
        broken = {"value": True}

        def on_init(inst, ctx):
            if broken["value"]:
                raise RuntimeError("still broken")

        cls = scripted_module("mod.flaky", critical=True, on_init=on_init)
        engine.register_module(cls())
        with pytest.raises(CoreInitializationError):
            engine.start()
        assert engine.state is CoreState.FAILED

        # Fix the module and start again — full recovery.
        broken["value"] = False
        report = engine.start()
        assert engine.state is CoreState.RUNNING
        assert report.status is HealthStatus.OK
        assert engine.module_state("mod.flaky") is ModuleState.ACTIVE
        inits = [c for c in cls.calls if c[0] == "initialize"]
        assert len(inits) == 2  # failed once, then succeeded

    def test_recovery_restores_degraded_engine(self, engine_factory):
        engine = engine_factory()
        broken = {"value": True}

        def on_init(inst, ctx):
            if broken["value"]:
                raise RuntimeError("nope")

        engine.register_module(scripted_module("mod.opt", on_init=on_init))
        engine.register_module(scripted_module("mod.ok"))
        engine.start()
        assert engine.state is CoreState.DEGRADED
        # While DEGRADED, start() is idempotent (no auto retry)...
        engine.start()
        assert engine.state is CoreState.DEGRADED
        # ...an explicit restart retries the failed module.
        broken["value"] = False
        engine.restart()
        assert engine.state is CoreState.RUNNING
        assert engine.module_state("mod.opt") is ModuleState.ACTIVE


class TestShutdownFailure:
    def test_core_shutdown_error_state_consistent(self, engine_factory):
        engine = engine_factory()

        def on_shutdown(inst, reason):
            raise RuntimeError("cannot die quietly")

        engine.register_module(scripted_module("mod.bad", on_shutdown=on_shutdown))
        engine.register_module(scripted_module("mod.good"))
        engine.start()
        with pytest.raises(CoreShutdownError) as exc:
            engine.stop()
        assert exc.value.context["cause_code"] == "MODULE_SHUTDOWN_FAILED"
        # Core still reaches STOPPED deterministically.
        assert engine.state is CoreState.STOPPED
        assert engine.module_state("mod.good") is ModuleState.STOPPED
        assert engine.module_state("mod.bad") is ModuleState.FAILED
        # And a fresh start afterwards works.
        engine.start()
        assert engine.state is CoreState.RUNNING


class TestModuleApi:
    def test_suspend_resume_via_engine(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        engine.suspend_module("mod.a", "maintenance")
        assert engine.module_state("mod.a") is ModuleState.SUSPENDED
        engine.resume_module("mod.a")
        assert engine.module_state("mod.a") is ModuleState.ACTIVE

    def test_suspend_not_active_rejected(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        with pytest.raises(InvalidTransitionError):
            engine.suspend_module("mod.a")

    def test_start_module_after_engine_running(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        engine.register_module(scripted_module("mod.late"))
        engine.start_module("mod.late")
        assert engine.module_state("mod.late") is ModuleState.ACTIVE

    def test_module_info_and_infos(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a", capabilities=("c:d",)))
        info = engine.module_info("mod.a")
        assert info.id == "mod.a"
        assert info.capabilities == ("c:d",)
        assert engine.module_info("mod.ghost") is None
        assert len(engine.module_infos()) == 1

    def test_unregister_module(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        engine.unregister_module("mod.a")
        assert engine.module_state("mod.a") is ModuleState.REMOVED

    def test_get_service(self, engine_factory):
        engine = engine_factory()

        def on_init(inst, ctx):
            ctx.register("mod.a.svc", dict)

        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.start()
        assert engine.has_service("mod.a.svc")
        assert engine.get_service("mod.a.svc") == {}


class TestDiscoveryIntegration:
    def test_discover_and_start_package(self, engine_factory):
        engine = engine_factory()
        metas = engine.discover("sample_pkg")
        assert {m.id for m in metas} == {"sample.alpha", "sample.beta"}
        engine.start()
        assert engine.state is CoreState.RUNNING
        assert engine.module_state("sample.beta") is ModuleState.ACTIVE


class TestHealthAndDiagnostics:
    def test_health_report_structure(self, engine_factory):
        engine = engine_factory()

        def on_init(inst, ctx):
            ctx.register("mod.a.svc", dict)

        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.start()
        report = engine.health()
        names = [c.name for c in report.components]
        assert "core" in names
        assert "module.mod.a" in names
        assert "modules" in names
        assert "services" in names
        assert "dependencies" in names
        assert report.status is HealthStatus.OK

    def test_failed_service_degrades_health(self, engine_factory):
        engine = engine_factory()

        def on_init(inst, ctx):
            ctx.register("mod.a.svc", lambda: (_ for _ in ()).throw(RuntimeError("x")))
            ctx.resolve("mod.a.svc")

        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.start()  # module init fails (optional) -> degraded anyway
        report = engine.health()
        assert report.status in (HealthStatus.DEGRADED, HealthStatus.FAILED)

    def test_diagnostics_snapshot(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        diag = engine.diagnostics()
        assert diag["state"] == "RUNNING"
        assert diag["api_version"] == "1.0.0"
        assert diag["plan"] == ["mod.a"]
        assert diag["plan_ok"] is True
        assert diag["modules"]["by_state"]["ACTIVE"] == 1
        assert "timings_ms" in diag and "last_start_ms" in diag["timings_ms"]
        assert diag["services"]["total"] == 0
        assert diag["events"]["emitted"] > 0
        assert isinstance(diag["history"], list)

    def test_diagnostics_redacts_config_secrets(self, engine_factory):
        engine = engine_factory(
            config={"core": {"log_level": "CRITICAL"},
                    "db": {"password": "super-secret"}}
        )
        engine.start()
        diag = engine.diagnostics()
        assert diag["config"]["db"]["password"] == "***REDACTED***"
        assert "super-secret" not in repr(diag)

    def test_health_as_dict_redacted(self, engine_factory):
        engine = engine_factory()
        engine.start()
        d = engine.health().as_dict()
        assert d["status"]
        assert isinstance(d["components"], list)


class TestConfigurationIntegration:
    def test_env_configuration_loaded(self, monkeypatch):
        monkeypatch.setenv("OMAR_CORE__LOG_LEVEL", "ERROR")
        cfg = Config.load()
        engine = CoreEngine(cfg)
        assert engine.config.get("core.log_level") == "ERROR"
        engine.stop()

    def test_module_config_subtree_visible_to_module(self, engine_factory):
        captured = {}

        def on_init(inst, ctx):
            captured["config"] = dict(ctx.config)

        engine = engine_factory(
            config={"modules": {"mod.a": {"tier": "gold", "limit": 5}}}
        )
        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.start()
        assert captured["config"] == {"tier": "gold", "limit": 5}

    def test_missing_module_config_is_empty(self, engine_factory):
        captured = {}

        def on_init(inst, ctx):
            captured["config"] = dict(ctx.config)

        engine = engine_factory()
        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.start()
        assert captured["config"] == {}

    def test_non_mapping_config_rejected(self):
        from omar_core.engine import overrides_guard

        with pytest.raises(CoreStateError):
            overrides_guard(["not", "a", "mapping"])  # type: ignore[arg-type]


class TestEventIntegration:
    def test_module_lifecycle_events_flow(self, engine_factory):
        engine = engine_factory()
        seen = []
        engine.events.subscribe("module.*", seen.append)
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        engine.stop()
        topics = [e.topic for e in seen]
        assert "module.registered" in topics
        assert "module.initializing" in topics
        assert "module.active" in topics
        assert "module.stopping" in topics
        assert "module.stopped" in topics

    def test_module_emits_and_consumes_events(self, engine_factory):
        got = []

        def on_init(inst, ctx):
            ctx.subscribe("data.updated", got.append)

        def on_activate(inst):
            inst.context.emit("data.updated", {"rows": 3})

        engine = engine_factory()
        engine.register_module(
            scripted_module("mod.a", on_init=on_init, on_activate=on_activate)
        )
        engine.register_module(scripted_module("mod.b"))
        engine.start()
        assert len(got) == 1
        assert got[0].get("rows") == 3
        assert got[0].source == "mod.a"  # source stamped by context

    def test_core_event_stats(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        stats = engine.events.stats
        assert stats["emitted"] > 0
        assert stats["handler_errors"] == 0
