"""Architectural safety tests: validation, limits, redaction, isolation."""

import pytest

from omar_core import (
    Config,
    CoreEngine,
    DependencySpec,
    ModuleState,
    ServiceRegistry,
)
from omar_core.errors import (
    ModuleError,
    ModuleValidationError,
    ServiceError,
    ServiceValidationError,
)
from omar_core.events import EventBus, EventBusError
from omar_core.redaction import REDACTED

from conftest import scripted_module


class TestMetadataValidationSafety:
    @pytest.mark.parametrize(
        "bad_id",
        [
            "../evil",
            "a/b/path",
            "UPPER.CASE",
            "1st.lead",
            "trailing.",
            "-dash.lead",
            "space here",
            "semi;colon",
            "x" * 200,
        ],
    )
    def test_unsafe_module_ids_rejected(self, bad_id):
        engine = CoreEngine({"core": {"log_level": "CRITICAL"}})

        class Sneaky:
            pass

        from omar_core import Module as RealModule
        from omar_core import ModuleMetadata

        class M(RealModule):
            metadata = ModuleMetadata(id=bad_id, name="S", version="1.0.0")

            def initialize(self, context) -> None:
                pass

        with pytest.raises(ModuleValidationError):
            engine.register_module(M())
        assert engine.module_infos() == ()
        engine.stop()

    @pytest.mark.parametrize("bad", ["UPPER.svc", "1svc", "has space", "x" * 200])
    def test_unsafe_service_names_rejected(self, bad):
        reg = ServiceRegistry()
        with pytest.raises(ServiceValidationError):
            reg.register(bad, dict)


class TestReservedNames:
    def test_module_cannot_register_core_services(self):
        engine = CoreEngine({"core": {"log_level": "CRITICAL"}})
        seen = {}

        def on_init(inst, ctx):
            try:
                ctx.register("core.internal", dict)
            except ServiceValidationError as exc:
                seen["error"] = exc

        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.start()
        assert isinstance(seen.get("error"), ServiceValidationError)
        assert not engine.registry.has("core.internal")
        engine.stop()

    def test_core_may_register_core_services(self):
        reg = ServiceRegistry()
        reg.register("core.clock", dict, owner="core")
        assert reg.has("core.clock")

    def test_service_owner_required(self):
        reg = ServiceRegistry(require_owner=True)
        with pytest.raises(ServiceValidationError):
            reg.register("svc.x", dict, owner="")


class TestResourceLimits:
    def test_max_modules_limit(self):
        engine = CoreEngine({"core": {"log_level": "CRITICAL", "max_modules": 3}})
        for i in range(3):
            engine.register_module(scripted_module(f"mod.m{i}"))
        with pytest.raises(ModuleError) as exc:
            engine.register_module(scripted_module("mod.overflow"))
        assert exc.value.code == "MODULE_LIMIT"
        engine.stop()

    def test_max_services_limit(self):
        reg = ServiceRegistry(max_services=5)
        for i in range(5):
            reg.register(f"svc.s{i}", dict)
        with pytest.raises(ServiceError) as exc:
            reg.register("svc.overflow", dict)
        assert exc.value.code == "SERVICE_LIMIT"

    def test_event_handler_limit_from_config(self):
        engine = CoreEngine(
            {"core": {"log_level": "CRITICAL", "event_handler_limit": 2}}
        )
        engine.events.subscribe("t", lambda e: None)
        engine.events.subscribe("t", lambda e: None)
        with pytest.raises(EventBusError):
            engine.events.subscribe("t", lambda e: None)
        engine.stop()

    def test_too_many_dependencies_rejected(self):
        deps = tuple(DependencySpec(f"d.mod{i}") for i in range(513))
        from omar_core import ModuleMetadata

        meta = ModuleMetadata(id="m.big", name="Big", version="1.0.0",
                              dependencies=deps)
        with pytest.raises(ModuleValidationError):
            meta.validate("1.0.0")


class TestLifecycleValidation:
    def test_unregister_while_active_blocked(self):
        engine = CoreEngine({"core": {"log_level": "CRITICAL"}})
        engine.register_module(scripted_module("mod.a"))
        engine.start()
        from omar_core.errors import InvalidTransitionError

        with pytest.raises(InvalidTransitionError):
            engine.unregister_module("mod.a")
        engine.stop()

    def test_suspend_unstarted_blocked(self):
        engine = CoreEngine({"core": {"log_level": "CRITICAL"}})
        engine.register_module(scripted_module("mod.a"))
        from omar_core.errors import InvalidTransitionError

        with pytest.raises(InvalidTransitionError):
            engine.suspend_module("mod.a")
        engine.stop()

    def test_start_twice_no_state_corruption(self):
        engine = CoreEngine({"core": {"log_level": "CRITICAL"}})
        cls = scripted_module("mod.a")
        engine.register_module(cls())
        engine.start()
        engine.start()
        assert engine.state.value == "RUNNING"
        assert sum(1 for c in cls.calls if c[0] == "initialize") == 1
        engine.stop()


class TestConfigSecretProtection:
    def test_env_secret_never_in_diagnostics(self, monkeypatch):
        monkeypatch.setenv("OMAR_DB__API_KEY", "sk-live-super-secret")
        monkeypatch.setenv("OMAR_CORE__LOG_LEVEL", "CRITICAL")
        cfg = Config.load()
        engine = CoreEngine(cfg)
        engine.start()
        diag = engine.diagnostics()
        assert diag["config"]["db"]["api_key"] == REDACTED
        assert "sk-live-super-secret" not in repr(diag)
        assert "sk-live-super-secret" not in repr(engine.health().as_dict())
        engine.stop()

    def test_config_repr_redacts(self):
        cfg = Config({"auth": {"token": "abc123"}})
        assert "abc123" not in repr(cfg)

    def test_module_config_keeps_module_secrets_from_diagnostics(self, engine_factory):
        engine = engine_factory(
            config={"modules": {"mod.a": {"signing_key": "module-secret"}}}
        )
        engine.start()
        diag = engine.diagnostics()
        assert "module-secret" not in repr(diag)
        engine.stop()

    def test_error_context_redaction_helper(self):
        # Structured errors may carry context; helpers redact before display.
        from omar_core.errors import OmarError
        from omar_core.redaction import redact

        err = OmarError("boom", context={"password": "leak", "module": "a"})
        safe = redact(err.context)
        assert safe["password"] == REDACTED
        assert safe["module"] == "a"


class TestNoUnsafeDynamicExecution:
    def test_discovery_only_imports_package_modules(self, engine_factory):
        # Discovery walks pkgutil + importlib — no exec/eval/__import__
        # of arbitrary strings, no code objects compiled at runtime.
        import omar_core.manager as manager_mod
        import inspect

        source = inspect.getsource(manager_mod)
        assert "exec(" not in source
        assert "eval(" not in source
        assert "compile(" not in source
        engine = engine_factory()
        engine.discover("sample_pkg")
        engine.start()
        assert engine.state.value == "RUNNING"
        engine.stop()

    def test_factory_results_type_checked(self):
        reg = ServiceRegistry()
        reg.register("svc.i", list, interface=dict)
        from omar_core.errors import ServiceValidationError

        with pytest.raises(ServiceValidationError):
            reg.resolve("svc.i")


class TestIsolationBoundaries:
    def test_module_cannot_reach_other_module_instances(self, engine_factory):
        captured = {}

        def on_init(inst, ctx):
            captured["ctx"] = ctx

        engine = engine_factory()
        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.register_module(scripted_module("mod.b"))
        engine.start()
        ctx = captured["ctx"]
        # module_info gives metadata + state only — never an instance.
        info = ctx.module_info("mod.b")
        assert info.id == "mod.b"
        assert not hasattr(info, "instance")
        assert "instance" not in info.as_dict()
        # No public route to the engine/registry.
        assert not hasattr(ctx, "engine")
        assert not hasattr(ctx, "registry")
        engine.stop()

    def test_module_registration_owner_is_forced(self, engine_factory):
        captured = {}

        def on_init(inst, ctx):
            captured["ctx"] = ctx
            ctx.register("owned.svc", dict)

        engine = engine_factory()
        engine.register_module(scripted_module("mod.a", on_init=on_init))
        engine.start()
        assert engine.registry.describe("owned.svc")["owner"] == "mod.a"
        # A module cannot claim another owner: the context API has no
        # owner parameter at all.
        import inspect
        from omar_core.module import ModuleContext

        sig = inspect.signature(ModuleContext.register)
        assert "owner" not in sig.parameters
        engine.stop()

    def test_failed_isolation_does_not_corrupt_registry(self, engine_factory):
        engine = engine_factory()

        def on_init(inst, ctx):
            ctx.register("half.svc", dict)
            raise RuntimeError("halfway")

        engine.register_module(scripted_module("mod.bad", on_init=on_init))
        engine.register_module(scripted_module("mod.good"))
        engine.start()
        # Failed module left no services behind; good module unaffected.
        assert not engine.registry.has("half.svc")
        assert engine.module_state("mod.good") is ModuleState.ACTIVE
        engine.stop()
        assert engine.registry.stats()["total"] == 0
