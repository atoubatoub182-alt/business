"""End-to-end integration tests: multi-module startup, failure, recovery."""

import pytest

from omar_core import (
    CoreEngine,
    CoreState,
    DependencySpec,
    HealthStatus,
    ModuleState,
    ServiceLifetime,
)
from omar_core.errors import (
    CoreInitializationError,
    ModuleInitializationError,
)

from conftest import failing_module, scripted_module


def build_research_engine(engine: CoreEngine, *, fail_provider: bool = False,
                          fail_risk: bool = False) -> dict:
    """Wire a small financial-research-shaped module graph.

    data.provider -> research.engine -> risk.checks -> report.writer
                  \\-> ui.shell (optional consumer)
    """
    calls: list[tuple] = []
    services: dict[str, object] = {}

    def provider_init(inst, ctx):
        ctx.register("data.feed", dict, lifetime=ServiceLifetime.SINGLETON)
        ctx.register("data.clock", object, lifetime=ServiceLifetime.TRANSIENT)
        if fail_provider:
            raise RuntimeError("provider down")

    def research_init(inst, ctx):
        inst.feed = ctx.resolve("data.feed")
        inst.sub = ctx.subscribe("data.pulse", lambda e: calls.append(("pulse", e.get("n"))))
        ctx.register("research.model", lambda: {"weights": [1, 2, 3]})

    def risk_init(inst, ctx):
        inst.model = ctx.resolve("research.model")
        ctx.register("risk.limits", dict, lifetime=ServiceLifetime.SCOPED)
        if fail_risk:
            raise RuntimeError("risk engine down")

    def report_init(inst, ctx):
        inst.limits = ctx.resolve("risk.limits")
        ctx.emit("report.ready", {"rows": 10})

    def ui_init(inst, ctx):
        # optional dependency on risk: must survive risk failure
        inst.model = ctx.try_resolve("research.model")

    engine.register_module(scripted_module(
        "data.provider", capabilities=("data:ingest",),
        on_init=provider_init, on_shutdown=lambda i, r: calls.append(("provider_down", r)),
    ))
    engine.register_module(scripted_module(
        "research.engine",
        deps=(DependencySpec("data.provider"),
              DependencySpec("data.feed", kind="service")),
        on_init=research_init, on_suspend=lambda i, r: calls.append(("research_suspend", r)),
    ))
    engine.register_module(scripted_module(
        "risk.checks",
        deps=(DependencySpec("research.engine"),
              DependencySpec("research.model", kind="service")),
        critical=True,
        on_init=risk_init,
    ))
    engine.register_module(scripted_module(
        "report.writer",
        deps=(DependencySpec("risk.checks"),
              DependencySpec("risk.limits", kind="service")),
        on_init=report_init,
    ))
    engine.register_module(scripted_module(
        "ui.shell",
        deps=(DependencySpec("research.engine"),
              DependencySpec("risk.checks", required=False)),
        on_init=ui_init,
    ))
    return {"calls": calls, "services": services}


class TestFullStartupShutdown:
    def test_complete_lifecycle(self, engine_factory):
        engine = engine_factory()
        trace = build_research_engine(engine)

        report = engine.start()
        assert engine.state is CoreState.RUNNING
        assert report.status is HealthStatus.OK

        # Dependency-correct plan.
        plan = engine.plan()
        order = plan.order
        assert order.index("data.provider") < order.index("research.engine")
        assert order.index("research.engine") < order.index("risk.checks")
        assert order.index("risk.checks") < order.index("report.writer")
        assert order.index("data.provider") < order.index("ui.shell")

        # All modules active.
        assert all(
            i.state is ModuleState.ACTIVE for i in engine.module_infos()
        )

        # Services resolved across module boundaries.
        feed = engine.get_service("data.feed")
        assert isinstance(feed, dict)
        clock1 = engine.get_service("data.clock")
        clock2 = engine.get_service("data.clock")
        assert clock1 is not clock2  # transient

        # Event emitted by report.writer during init was observable.
        got = []
        engine.events.subscribe("report.ready", got.append)
        # (emitted before subscription — re-emit check via direct emit)
        engine.modules.instance("report.writer").context.emit("report.ready", {"rows": 11})
        assert got and got[0].get("rows") == 11

        # Clean shutdown in reverse start order.
        engine.stop()
        assert engine.state is CoreState.STOPPED
        assert all(
            i.state is ModuleState.STOPPED for i in engine.module_infos()
        )
        # No module-owned services or scopes leaked.
        stats = engine.registry.stats()
        assert stats["total"] == 0
        assert stats["scopes"] == 0
        assert trace["calls"]  # shutdown hooks ran

    def test_suspend_resume_mid_flight(self, engine_factory):
        engine = engine_factory()
        build_research_engine(engine)
        engine.start()
        engine.suspend_module("research.engine", "rebalancing")
        assert engine.module_state("research.engine") is ModuleState.SUSPENDED
        # Suspended module's services remain available (not torn down).
        assert engine.has_service("data.feed")
        engine.resume_module("research.engine")
        assert engine.module_state("research.engine") is ModuleState.ACTIVE
        assert engine.health().status is HealthStatus.OK
        engine.stop()

    def test_repeated_cycles(self, engine_factory):
        engine = engine_factory()
        cls = scripted_module("mod.cycle")
        engine.register_module(cls())
        for i in range(3):
            engine.start()
            assert engine.state is CoreState.RUNNING
            engine.stop()
            assert engine.state is CoreState.STOPPED
        inits = [c for c in cls.calls if c[0] == "initialize"]
        shuts = [c for c in cls.calls if c[0] == "shutdown"]
        assert len(inits) == 3
        assert len(shuts) == 3
        assert engine.registry.stats()["scopes"] == 0


class TestFailurePropagationAndRecovery:
    def test_provider_failure_aborts_because_critical_dependent(self, engine_factory):
        engine = engine_factory()
        build_research_engine(engine, fail_provider=True)
        # data.provider fails -> propagation fails research.engine ->
        # risk.checks is critical and could not start -> core aborts safely.
        with pytest.raises(CoreInitializationError) as exc:
            engine.start()
        inner = exc.value.context["cause_context"]
        assert inner["failed_dependency"] == "data.provider"
        assert engine.state is CoreState.FAILED
        assert engine.module_state("data.provider") is ModuleState.FAILED
        assert engine.module_state("research.engine") is ModuleState.FAILED
        assert engine.module_state("risk.checks") is ModuleState.FAILED
        # Error explanations mention the culprit.
        assert "provider down" in engine.module_info("data.provider").error
        # Nothing left half-running.
        assert all(
            i.state in (ModuleState.FAILED, ModuleState.STOPPED,
                        ModuleState.REGISTERED)
            for i in engine.module_infos()
        )

    def test_critical_risk_failure_aborts_startup(self, engine_factory):
        engine = engine_factory()
        build_research_engine(engine, fail_risk=True)
        with pytest.raises(CoreInitializationError):
            engine.start()
        # risk.checks is critical AND fails its own init -> startup aborts.
        assert engine.state is CoreState.FAILED
        # Modules started before the critical failure were rolled back.
        assert engine.module_state("data.provider") is ModuleState.STOPPED
        assert engine.module_state("research.engine") is ModuleState.STOPPED

    def test_non_critical_mid_chain_failure_isolates(self, engine_factory):
        engine = engine_factory()
        # risk NOT critical here: rebuild with critical=False variant
        def provider_init(inst, ctx):
            ctx.register("data.feed", dict)

        def risk_init(inst, ctx):
            raise RuntimeError("risk down")

        engine.register_module(
            scripted_module("data.provider", on_init=provider_init)
        )
        engine.register_module(scripted_module(
            "research.engine", deps=(DependencySpec("data.provider"),)
        ))
        engine.register_module(scripted_module(
            "risk.checks",
            deps=(DependencySpec("research.engine"),),
            on_init=risk_init,
        ))
        engine.register_module(scripted_module(
            "report.writer", deps=(DependencySpec("risk.checks"),)
        ))
        engine.register_module(scripted_module(
            "ui.shell", deps=(DependencySpec("research.engine"),)
        ))
        report = engine.start()
        assert engine.state is CoreState.DEGRADED
        assert report.status is HealthStatus.DEGRADED
        assert engine.module_state("data.provider") is ModuleState.ACTIVE
        assert engine.module_state("research.engine") is ModuleState.ACTIVE
        assert engine.module_state("risk.checks") is ModuleState.FAILED
        assert engine.module_state("report.writer") is ModuleState.FAILED  # required chain
        assert engine.module_state("ui.shell") is ModuleState.ACTIVE  # unrelated
        assert "risk down" in engine.module_info("risk.checks").error
        assert "risk.checks" in engine.module_info("report.writer").error

    def test_full_recovery_after_failure(self, engine_factory):
        engine = engine_factory()
        broken = {"value": True}

        def risk_init(inst, ctx):
            if broken["value"]:
                raise RuntimeError("flaky risk")

        def provider_init(inst, ctx):
            ctx.register("data.feed", dict)

        engine.register_module(scripted_module("data.provider", on_init=provider_init))
        engine.register_module(scripted_module(
            "research.engine", deps=(DependencySpec("data.provider"),)
        ))
        engine.register_module(scripted_module(
            "risk.checks",
            deps=(DependencySpec("research.engine"),),
            critical=True,
            on_init=risk_init,
        ))
        with pytest.raises(CoreInitializationError):
            engine.start()
        assert engine.state is CoreState.FAILED

        broken["value"] = False
        engine.start()
        assert engine.state is CoreState.RUNNING
        assert engine.module_state("risk.checks") is ModuleState.ACTIVE
        # Dependents from the failed run are retried too.
        assert engine.module_state("research.engine") is ModuleState.ACTIVE

    def test_failure_injection_matrix(self, engine_factory):
        """Which module fails must not affect unrelated modules."""
        modules = ["aa.base", "bb.mid", "cc.leaf", "dd.side"]
        for failing in modules:
            engine = engine_factory()
            plan = {
                "aa.base": (),
                "bb.mid": (DependencySpec("aa.base"),),
                "cc.leaf": (DependencySpec("bb.mid"),),
                "dd.side": (),
            }
            for mid in modules:
                if mid == failing:
                    cls = failing_module(mid)
                else:
                    cls = scripted_module(mid, deps=plan[mid])
                engine.register_module(cls())
            engine.start()
            assert engine.state is CoreState.DEGRADED, failing
            # The failing module and its required dependents failed...
            if failing == "aa.base":
                assert engine.module_state("aa.base") is ModuleState.FAILED
                assert engine.module_state("bb.mid") is ModuleState.FAILED
                assert engine.module_state("cc.leaf") is ModuleState.FAILED
                assert engine.module_state("dd.side") is ModuleState.ACTIVE
            elif failing == "bb.mid":
                assert engine.module_state("aa.base") is ModuleState.ACTIVE
                assert engine.module_state("bb.mid") is ModuleState.FAILED
                assert engine.module_state("cc.leaf") is ModuleState.FAILED
                assert engine.module_state("dd.side") is ModuleState.ACTIVE
            elif failing == "cc.leaf":
                assert engine.module_state("aa.base") is ModuleState.ACTIVE
                assert engine.module_state("bb.mid") is ModuleState.ACTIVE
                assert engine.module_state("cc.leaf") is ModuleState.FAILED
                assert engine.module_state("dd.side") is ModuleState.ACTIVE
            else:  # dd.side — leaf failure, nothing else affected
                assert engine.module_state("aa.base") is ModuleState.ACTIVE
                assert engine.module_state("bb.mid") is ModuleState.ACTIVE
                assert engine.module_state("cc.leaf") is ModuleState.ACTIVE
                assert engine.module_state("dd.side") is ModuleState.FAILED
            engine.stop()


class TestServiceIntegrationAcrossModules:
    def test_scoped_service_isolated_per_module(self, engine_factory):
        seen = {}

        def init_a(inst, ctx):
            ctx.register("shared.pool", dict, lifetime=ServiceLifetime.SCOPED)
            seen["a"] = ctx.resolve("shared.pool")

        def init_b(inst, ctx):
            seen["b"] = ctx.resolve("shared.pool")

        engine = engine_factory()
        engine.register_module(scripted_module("mod.a", on_init=init_a))
        engine.register_module(scripted_module(
            "mod.b", deps=(DependencySpec("mod.a"),), on_init=init_b
        ))
        engine.start()
        assert isinstance(seen["a"], dict)
        assert seen["a"] is not seen["b"]  # per-scope instances
        engine.stop()
        assert engine.registry.stats()["scopes"] == 0

    def test_singleton_shared_across_modules(self, engine_factory):
        seen = {}

        def init_a(inst, ctx):
            ctx.register("shared.ledger", dict)

        def init_b(inst, ctx):
            seen["b"] = ctx.resolve("shared.ledger")

        def init_c(inst, ctx):
            seen["c"] = ctx.resolve("shared.ledger")

        engine = engine_factory()
        engine.register_module(scripted_module("mod.a", on_init=init_a))
        engine.register_module(scripted_module(
            "mod.b", deps=(DependencySpec("mod.a"),), on_init=init_b
        ))
        engine.register_module(scripted_module(
            "mod.c", deps=(DependencySpec("mod.a"),), on_init=init_c
        ))
        engine.start()
        assert seen["b"] is seen["c"]
        engine.stop()

    def test_duplicate_service_registration_between_modules(self, engine_factory):
        def init_a(inst, ctx):
            ctx.register("dup.svc", dict)

        def init_b(inst, ctx):
            ctx.register("dup.svc", list)  # conflict!

        engine = engine_factory()
        engine.register_module(scripted_module("mod.a", on_init=init_a))
        engine.register_module(scripted_module("mod.b", on_init=init_b))
        engine.start()
        assert engine.state is CoreState.DEGRADED
        assert engine.module_state("mod.a") is ModuleState.ACTIVE
        assert engine.module_state("mod.b") is ModuleState.FAILED
        assert "already registered" in engine.module_info("mod.b").error

    def test_stop_cleans_module_services_and_scopes(self, engine_factory):
        engine = engine_factory()

        def init_a(inst, ctx):
            ctx.register("temp.svc", dict)
            ctx.register("temp.pool", dict, lifetime=ServiceLifetime.SCOPED)
            ctx.resolve("temp.pool")

        engine.register_module(scripted_module("mod.a", on_init=init_a))
        engine.start()
        assert engine.registry.has("temp.svc")
        engine.stop()
        assert not engine.registry.has("temp.svc")
        assert engine.registry.stats()["scopes"] == 0
        assert engine.registry.names(owner="mod.a") == ()


class TestDeterministicPlans:
    def test_plan_stable_across_engines(self, engine_factory):
        def build(reverse: bool):
            engine = engine_factory()
            specs = [
                ("app.ui", (DependencySpec("app.core"),)),
                ("app.core", (DependencySpec("lib.base"),)),
                ("lib.base", ()),
                ("app.extra", (DependencySpec("lib.base"),)),
            ]
            if reverse:
                specs = list(reversed(specs))
            for mid, deps in specs:
                engine.register_module(scripted_module(mid, deps=deps))
            return engine.plan().order

        assert build(False) == build(True)
        # And the order respects dependencies.
        order = build(False)
        assert order.index("lib.base") < order.index("app.core")
        assert order.index("app.core") < order.index("app.ui")

    def test_plan_matches_manager_plan(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        engine.register_module(scripted_module(
            "mod.b", deps=(DependencySpec("mod.a"),)
        ))
        assert engine.plan().order == engine.modules.plan().order


class TestLateRegistration:
    def test_register_after_start_then_start_module(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        assert engine.state is CoreState.RUNNING

        engine.register_module(scripted_module(
            "mod.late", deps=(DependencySpec("mod.a"),)
        ))
        # Registered after start: stays REGISTERED until explicitly started.
        assert engine.module_state("mod.late") is ModuleState.REGISTERED
        engine.start_module("mod.late")
        assert engine.module_state("mod.late") is ModuleState.ACTIVE
        # Engine stays RUNNING throughout.
        assert engine.state is CoreState.RUNNING
        engine.stop()

    def test_late_module_with_missing_dependency(self, engine_factory):
        engine = engine_factory()
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        engine.register_module(scripted_module(
            "mod.late", deps=(DependencySpec("mod.ghost"),)
        ))
        with pytest.raises(ModuleInitializationError):
            engine.start_module("mod.late")
        assert engine.module_state("mod.late") is ModuleState.FAILED
        # Core unaffected.
        assert engine.state is CoreState.RUNNING
        engine.stop()
