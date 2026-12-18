"""Module Manager tests: registration, discovery, lifecycle, isolation."""

import pytest

from omar_core import (
    Config,
    DependencySpec,
    EventBus,
    ModuleState,
    ServiceLifetime,
    ServiceRegistry,
)
from omar_core.errors import (
    DependencyError,
    DuplicateModuleError,
    IncompatibleModuleError,
    InvalidTransitionError,
    MissingDependencyError,
    ModuleError,
    ModuleInitializationError,
    ModuleNotFoundError,
    ModuleShutdownError,
    ModuleValidationError,
    OmarError,
)
from omar_core.manager import ModuleManager

from conftest import failing_module, scripted_module


def make_manager(config: dict | None = None) -> tuple[ModuleManager, ServiceRegistry, EventBus]:
    events = EventBus()
    registry = ServiceRegistry(events=events)
    cfg = Config(config or {"core": {"log_level": "CRITICAL"}})
    manager = ModuleManager(
        registry=registry,
        events=events,
        config=cfg,
        core_version="1.0.0",
    )
    return manager, registry, events


class TestRegistration:
    def test_register_instance_reaches_registered(self):
        manager, _, events = make_manager()
        cls = scripted_module("mod.a")
        meta = manager.register(cls())
        assert meta.id == "mod.a"
        assert manager.state("mod.a") is ModuleState.REGISTERED
        history = manager.history("mod.a")
        assert [(h.from_state, h.to_state) for h in history] == [
            ("DISCOVERED", "VALIDATED"),
            ("VALIDATED", "REGISTERED"),
        ]

    def test_register_class_instantiates(self):
        manager, _, _ = make_manager()
        cls = scripted_module("mod.cls")
        manager.register(cls)
        assert manager.state("mod.cls") is ModuleState.REGISTERED
        assert len(cls.instances) == 1

    def test_duplicate_registration_rejected(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        with pytest.raises(DuplicateModuleError) as exc:
            manager.register(scripted_module("mod.a"))
        assert exc.value.context["existing_state"] == "REGISTERED"

    def test_duplicate_rejected_while_active(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.start()
        with pytest.raises(DuplicateModuleError):
            manager.register(scripted_module("mod.a"))

    def test_invalid_metadata_rejected_before_state_change(self):
        from omar_core import Module as RealModule
        from omar_core import ModuleMetadata

        class BadModule(RealModule):
            metadata = ModuleMetadata(id="BAD ID", name="Bad", version="1.0.0")

            def initialize(self, context) -> None:
                pass

        manager, _, _ = make_manager()
        with pytest.raises(ModuleValidationError):
            manager.register(BadModule())
        assert manager.infos() == ()

    def test_incompatible_api_rejected(self):
        from omar_core import Module as RealModule
        from omar_core import ModuleMetadata

        class FutureModule(RealModule):
            metadata = ModuleMetadata(
                id="mod.future", name="Future", version="1.0.0",
                api_version=">=2.0.0",
            )

            def initialize(self, context) -> None:
                pass

        manager, _, _ = make_manager()
        with pytest.raises(IncompatibleModuleError):
            manager.register(FutureModule())

    def test_non_module_rejected(self):
        manager, _, _ = make_manager()
        with pytest.raises(ModuleValidationError):
            manager.register(object())  # type: ignore[arg-type]

    def test_module_limit(self):
        manager, _, _ = make_manager({"core": {"max_modules": 2}})
        manager.register(scripted_module("mod.a"))
        manager.register(scripted_module("mod.b"))
        with pytest.raises(ModuleError) as exc:
            manager.register(scripted_module("mod.c"))
        assert exc.value.code == "MODULE_LIMIT"

    def test_unregistered_lookup_raises(self):
        manager, _, _ = make_manager()
        with pytest.raises(ModuleNotFoundError):
            manager.state("mod.ghost")

    def test_register_after_removal_allowed(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.unregister("mod.a")
        assert manager.state("mod.a") is ModuleState.REMOVED
        manager.register(scripted_module("mod.a"))
        assert manager.state("mod.a") is ModuleState.REGISTERED

    def test_cycle_between_modules_rejected_at_registration(self):
        manager, _, _ = make_manager()
        manager.register(
            scripted_module("mod.a", deps=(DependencySpec("mod.b"),))
        )
        with pytest.raises(OmarError) as exc:
            manager.register(
                scripted_module("mod.b", deps=(DependencySpec("mod.a"),))
            )
        assert "Circular" in str(exc.value)
        # First module untouched, second never registered.
        assert manager.state("mod.a") is ModuleState.REGISTERED
        with pytest.raises(ModuleNotFoundError):
            manager.state("mod.b")


class TestUnregister:
    def test_unregister_registered(self):
        manager, registry, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.unregister("mod.a")
        assert manager.state("mod.a") is ModuleState.REMOVED
        assert not registry.names(owner="mod.a")

    def test_unregister_active_rejected(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.start()
        with pytest.raises(InvalidTransitionError) as exc:
            manager.unregister("mod.a")
        assert "stop it first" in str(exc.value)

    def test_unregister_stopped(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.start()
        manager.stop()
        manager.unregister("mod.a")
        assert manager.state("mod.a") is ModuleState.REMOVED

    def test_unregister_removes_services(self):
        def on_init(inst, ctx):
            ctx.register("mod.a.svc", dict)

        manager, registry, _ = make_manager()
        manager.register(scripted_module("mod.a", on_init=on_init))
        manager.start()
        assert registry.has("mod.a.svc")
        manager.stop()
        manager.unregister("mod.a")
        assert not registry.has("mod.a.svc")


class TestLifecycle:
    def test_full_lifecycle_hook_order(self):
        manager, _, _ = make_manager()
        cls = scripted_module("mod.a")
        manager.register(cls())
        manager.start()
        manager.suspend("mod.a", "maintenance")
        manager.resume("mod.a")
        manager.stop("done")
        hooks = [(h[0], h[1]) for h in cls.calls]
        assert hooks == [
            ("initialize", "mod.a"),
            ("activate", "mod.a"),
            ("suspend", "mod.a"),
            ("resume", "mod.a"),
            ("shutdown", "mod.a"),
        ]

    def test_states_through_lifecycle(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        assert manager.state("mod.a") is ModuleState.REGISTERED
        manager.start()
        assert manager.state("mod.a") is ModuleState.ACTIVE
        manager.suspend("mod.a")
        assert manager.state("mod.a") is ModuleState.SUSPENDED
        manager.resume("mod.a")
        assert manager.state("mod.a") is ModuleState.ACTIVE
        manager.stop()
        assert manager.state("mod.a") is ModuleState.STOPPED

    def test_suspend_requires_active(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        with pytest.raises(InvalidTransitionError):
            manager.suspend("mod.a")

    def test_resume_requires_suspended(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        # Never started: resume is invalid.
        with pytest.raises(InvalidTransitionError):
            manager.resume("mod.a")
        manager.start()
        # Already ACTIVE: resume is an idempotent no-op.
        manager.resume("mod.a")
        assert manager.state("mod.a") is ModuleState.ACTIVE
        manager.suspend("mod.a")
        manager.resume("mod.a")
        assert manager.state("mod.a") is ModuleState.ACTIVE

    def test_suspend_hook_failure_keeps_active(self):
        def on_suspend(inst, reason):
            raise RuntimeError("cannot pause")

        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a", on_suspend=on_suspend))
        manager.start()
        with pytest.raises(RuntimeError):
            manager.suspend("mod.a")
        assert manager.state("mod.a") is ModuleState.ACTIVE

    def test_suspend_idempotent_when_already_suspended(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.start()
        manager.suspend("mod.a")
        manager.suspend("mod.a")  # no-op, no exception
        assert manager.state("mod.a") is ModuleState.SUSPENDED

    def test_repeated_start_does_not_reinitialize(self):
        manager, _, _ = make_manager()
        cls = scripted_module("mod.a")
        manager.register(cls())
        manager.start()
        manager.start()
        assert cls.calls.count(("initialize", "mod.a")) == 1
        assert manager.state("mod.a") is ModuleState.ACTIVE

    @staticmethod
    def _hook_count(cls, hook: str) -> int:
        return sum(1 for c in cls.calls if c[0] == hook)

    def test_restart_after_stop_reinitializes(self):
        manager, _, _ = make_manager()
        cls = scripted_module("mod.a")
        manager.register(cls())
        manager.start()
        manager.stop()
        manager.start()
        assert self._hook_count(cls, "initialize") == 2
        assert self._hook_count(cls, "shutdown") == 1
        assert manager.state("mod.a") is ModuleState.ACTIVE

    def test_stop_is_idempotent(self):
        manager, _, _ = make_manager()
        cls = scripted_module("mod.a")
        manager.register(cls())
        manager.start()
        manager.stop()
        manager.stop()  # no-op
        assert self._hook_count(cls, "shutdown") == 1

    def test_history_records_full_sequence(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.start()
        manager.stop()
        states = [(h.from_state, h.to_state) for h in manager.history("mod.a")]
        assert states == [
            ("DISCOVERED", "VALIDATED"),
            ("VALIDATED", "REGISTERED"),
            ("REGISTERED", "INITIALIZING"),
            ("INITIALIZING", "ACTIVE"),
            ("ACTIVE", "STOPPING"),
            ("STOPPING", "STOPPED"),
        ]


class TestOrderingAndIsolation:
    def test_dependency_ordering(self):
        manager, _, _ = make_manager()
        manager.register(
            scripted_module("app.ui", deps=(DependencySpec("app.engine"),))
        )
        manager.register(
            scripted_module(
                "app.engine", deps=(DependencySpec("app.data"),)
            )
        )
        manager.register(scripted_module("app.data"))
        plan = manager.start()
        assert plan.order == ("app.data", "app.engine", "app.ui")
        assert manager.started_order() == ("app.data", "app.engine", "app.ui")

    def test_optional_failure_does_not_crash_others(self):
        manager, _, events = make_manager()
        good = scripted_module("mod.good")
        bad = failing_module("mod.bad")
        manager.register(bad())
        manager.register(good())
        manager.start()  # must not raise
        assert manager.state("mod.good") is ModuleState.ACTIVE
        assert manager.state("mod.bad") is ModuleState.FAILED
        info = manager.info("mod.bad")
        assert "boom" in info.error
        assert events.handler_errors == ()  # failure was isolated, not raised

    def test_failed_module_services_cleaned_up(self):
        def on_init(inst, ctx):
            ctx.register("mod.bad.svc", dict)
            raise RuntimeError("after register")

        manager, registry, _ = make_manager()
        manager.register(scripted_module("mod.bad", on_init=on_init))
        manager.register(scripted_module("mod.good"))
        manager.start()
        assert manager.state("mod.bad") is ModuleState.FAILED
        assert not registry.has("mod.bad.svc")

    def test_critical_failure_rolls_back_started_modules(self):
        manager, _, _ = make_manager()
        early = scripted_module("aaa.early")
        critical = failing_module("mod.critical", critical=True, message="fatal")
        never = scripted_module("zzz.never")
        manager.register(early())
        manager.register(critical())
        manager.register(never())
        with pytest.raises(ModuleInitializationError) as exc:
            manager.start()
        assert exc.value.context["module"] == "mod.critical"
        assert "aaa.early" in exc.value.context["rolled_back"]
        assert manager.state("aaa.early") is ModuleState.STOPPED
        assert manager.state("mod.critical") is ModuleState.FAILED
        # Never reached: still REGISTERED (no hooks called).
        assert manager.state("zzz.never") is ModuleState.REGISTERED
        cls = never
        assert cls.calls == []

    def test_failure_propagates_to_required_dependents(self):
        manager, _, _ = make_manager()
        base = failing_module("dep.base")
        user = scripted_module("dep.user", deps=(DependencySpec("dep.base"),))
        transitive = scripted_module(
            "dep.top", deps=(DependencySpec("dep.user"),)
        )
        bystander = scripted_module("mod.bystander")
        manager.register(base())
        manager.register(user())
        manager.register(transitive())
        manager.register(bystander())
        manager.start()  # no raise: all optional
        assert manager.state("dep.base") is ModuleState.FAILED
        assert manager.state("dep.user") is ModuleState.FAILED
        assert manager.state("dep.top") is ModuleState.FAILED
        assert manager.state("mod.bystander") is ModuleState.ACTIVE
        # Propagated failure is explained.
        assert "dep.base" in manager.info("dep.user").error

    def test_optional_dependent_not_propagated(self):
        manager, _, _ = make_manager()
        base = failing_module("dep.base")
        opt_user = scripted_module(
            "dep.opt", deps=(DependencySpec("dep.base", required=False),)
        )
        manager.register(base())
        manager.register(opt_user())
        manager.start()
        assert manager.state("dep.base") is ModuleState.FAILED
        assert manager.state("dep.opt") is ModuleState.ACTIVE  # unaffected

    def test_missing_service_dependency_fails_module_isolated(self):
        manager, _, _ = make_manager()
        needy = scripted_module(
            "mod.needy",
            deps=(DependencySpec("svc.ghost", kind="service"),),
        )
        plain = scripted_module("mod.plain")
        manager.register(needy())
        manager.register(plain())
        manager.start()  # no raise
        assert manager.state("mod.needy") is ModuleState.FAILED
        assert "svc.ghost" in manager.info("mod.needy").error
        assert manager.state("mod.plain") is ModuleState.ACTIVE

    def test_service_dependency_satisfied_by_provider(self):
        got = {}

        def provide(inst, ctx):
            ctx.register("svc.feed", dict)

        def consume(inst, ctx):
            got["svc"] = ctx.resolve("svc.feed")

        manager, _, _ = make_manager()
        manager.register(scripted_module("aaa.provider", on_init=provide))
        manager.register(
            scripted_module(
                "zzz.consumer",
                deps=(DependencySpec("aaa.provider"),
                      DependencySpec("svc.feed", kind="service")),
                on_init=consume,
            )
        )
        manager.start()
        assert manager.state("zzz.consumer") is ModuleState.ACTIVE
        assert isinstance(got["svc"], dict)

    def test_version_conflict_between_modules(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.lib", version="1.0.0"))
        manager.register(
            scripted_module(
                "mod.user",
                deps=(DependencySpec("mod.lib", version=">=2.0.0"),),
            )
        )
        with pytest.raises(OmarError) as exc:
            manager.start()
        assert "Version conflict" in str(exc.value) or "requires" in str(exc.value)

    def test_shutdown_failure_aggregated(self):
        def on_shutdown(inst, reason):
            raise RuntimeError("shutdown exploded")

        manager, _, _ = make_manager()
        cls_bad = scripted_module("mod.bad", on_shutdown=on_shutdown)
        cls_good = scripted_module("mod.good")
        manager.register(cls_bad())
        manager.register(cls_good())
        manager.start()
        with pytest.raises(ModuleShutdownError) as exc:
            manager.stop()
        failures = exc.value.context["failures"]
        assert len(failures) == 1
        assert failures[0]["module"] == "mod.bad"
        # Both reached terminal states regardless.
        assert manager.state("mod.bad") is ModuleState.FAILED
        assert manager.state("mod.good") is ModuleState.STOPPED
        good_shuts = [c for c in cls_good.calls if c[0] == "shutdown"]
        assert len(good_shuts) == 1

    def test_cleanup_failure_fails_module_but_stops_rest(self):
        class Stuck:
            def close(self):
                raise RuntimeError("resource stuck")

        def on_init(inst, ctx):
            ctx.register("mod.stuck.svc", lambda: Stuck())
            ctx.resolve("mod.stuck.svc")  # instantiate -> cleanup will run

        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.stuck", on_init=on_init))
        manager.register(scripted_module("mod.fine"))
        manager.start()
        with pytest.raises(ModuleShutdownError) as exc:
            manager.stop()
        failures = exc.value.context["failures"]
        assert any("resource stuck" in f["error"] for f in failures)
        assert manager.state("mod.stuck") is ModuleState.FAILED
        assert manager.state("mod.fine") is ModuleState.STOPPED


class TestStartModule:
    def test_late_module_start(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.start()
        late = scripted_module("mod.late")
        manager.register(late)
        assert manager.state("mod.late") is ModuleState.REGISTERED
        manager.start_module("mod.late")
        assert manager.state("mod.late") is ModuleState.ACTIVE

    def test_start_module_idempotent_when_active(self):
        manager, _, _ = make_manager()
        cls = scripted_module("mod.a")
        manager.register(cls())
        manager.start()
        manager.start_module("mod.a")
        assert cls.calls.count(("initialize", "mod.a")) == 1

    def test_start_module_dependency_not_ready(self):
        manager, _, _ = make_manager()
        manager.register(
            scripted_module(
                "mod.user", deps=(DependencySpec("mod.provider"),)
            )
        )
        manager.register(scripted_module("mod.provider"))
        with pytest.raises(ModuleInitializationError):
            manager.start_module("mod.user")  # provider never started
        assert manager.state("mod.user") is ModuleState.FAILED

    def test_start_module_invalid_state(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.start()
        manager.suspend("mod.a")
        with pytest.raises(InvalidTransitionError):
            manager.start_module("mod.a")


class TestDiscovery:
    def test_discovers_modules_in_package(self):
        manager, _, _ = make_manager()
        metas = manager.discover("sample_pkg")
        ids = [m.id for m in metas]
        assert ids == ["sample.alpha", "sample.beta"]
        assert manager.state("sample.alpha") is ModuleState.REGISTERED
        assert manager.state("sample.beta") is ModuleState.REGISTERED

    def test_discovery_registers_dependencies_in_order(self):
        manager, _, _ = make_manager()
        manager.discover("sample_pkg")
        plan = manager.start()
        assert plan.order.index("sample.alpha") < plan.order.index("sample.beta")

    def test_discovery_without_registration(self):
        manager, _, _ = make_manager()
        metas = manager.discover("sample_pkg", register=False)
        assert len(metas) == 2
        assert manager.infos() == ()

    def test_discovery_missing_package(self):
        manager, _, _ = make_manager()
        with pytest.raises(ModuleValidationError) as exc:
            manager.discover("no.such.package")
        assert exc.value.code == "DISCOVERY_FAILED"

    def test_discovery_duplicate_id_conflict(self):
        manager, _, _ = make_manager()
        manager.discover("sample_pkg")
        with pytest.raises(DuplicateModuleError):
            manager.discover("sample_pkg")  # ids already registered


class TestViews:
    def test_info_snapshot_has_no_instance(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a", capabilities=("c:d",)))
        info = manager.info("mod.a")
        assert info.state is ModuleState.REGISTERED
        assert "instance" not in info.as_dict()

    def test_infos_excludes_removed_by_default(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.register(scripted_module("mod.b"))
        manager.unregister("mod.a")
        assert [i.id for i in manager.infos()] == ["mod.b"]
        assert len(manager.infos(include_removed=True)) == 2

    def test_context_exposes_no_engine_or_registry(self):
        captured = {}

        def on_init(inst, ctx):
            captured["ctx"] = ctx

        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a", on_init=on_init))
        manager.start()
        ctx = captured["ctx"]
        # No *public* attribute leaks the engine, registry, manager or
        # event bus — the context is the entire boundary.
        for attr in ("engine", "registry", "manager", "events", "bus", "core"):
            assert not hasattr(ctx, attr), attr
        public = [a for a in dir(ctx) if not a.startswith("_")]
        assert set(public) <= {
            "module_id", "metadata", "scope_id", "config", "log",
            "core_version", "resolve", "try_resolve", "has_service",
            "register", "emit", "subscribe", "module_state", "module_info",
        }
        # But it can resolve/emit/info through the boundary.
        assert ctx.module_id == "mod.a"
        assert ctx.module_state("mod.a") is ModuleState.ACTIVE
        assert ctx.module_info("mod.a").id == "mod.a"
        assert ctx.core_version == "1.0.0"

    def test_context_register_owns_module(self):
        captured = {}

        def on_init(inst, ctx):
            captured["ctx"] = ctx
            ctx.register("mod.own.svc", dict)

        manager, registry, _ = make_manager()
        manager.register(scripted_module("mod.a", on_init=on_init))
        manager.start()
        assert registry.describe("mod.own.svc")["owner"] == "mod.a"

    def test_context_scoped_service_resolution(self):
        captured = {}

        def on_init(inst, ctx):
            captured["ctx"] = ctx
            ctx.register(
                "mod.scoped", dict, lifetime=ServiceLifetime.SCOPED
            )

        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a", on_init=on_init))
        manager.start()
        ctx = captured["ctx"]
        first = ctx.resolve("mod.scoped")
        assert first is ctx.resolve("mod.scoped")
        manager.stop()
        # Scope disposed with the module.
        assert manager.stats()["by_state"].get("STOPPED") == 1

    def test_stats(self):
        manager, _, _ = make_manager()
        manager.register(scripted_module("mod.a"))
        manager.register(scripted_module("mod.b"))
        manager.start()
        stats = manager.stats()
        assert stats["total"] == 2
        assert stats["by_state"]["ACTIVE"] == 2
        assert stats["started_order"] == ["mod.a", "mod.b"]
