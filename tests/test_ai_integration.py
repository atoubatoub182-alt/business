"""Group 15 — core integration: module lifecycle, services, events,
health, restart, multi-engine isolation, external-provider failure."""

from __future__ import annotations

import pytest

from omar_ai import (
    AIIntelligenceModule,
    ChatRequest,
    ContextManager,
    InferenceService,
    ModelRouter,
    PromptManager,
)
from omar_ai.errors import ProviderServerError
from omar_core import (
    CoreEngine,
    DependencyKind,
    DependencySpec,
    HealthStatus,
    ModuleMetadata,
)
from tests.ai_utils import general, inference, make_engine


class TestModuleContract:
    def test_metadata_shape(self):
        meta = AIIntelligenceModule.metadata
        assert isinstance(meta, ModuleMetadata)
        assert meta.id == "ai.intelligence"
        assert meta.version == "1.2.0"
        assert any(
            d.kind is DependencyKind.SERVICE and d.name == "events"
            for d in meta.dependencies
        )
        assert any(d.name == "config" for d in meta.dependencies)
        assert "ai.inference:complete" in meta.capabilities

    def test_constructed_without_arguments(self):
        module = AIIntelligenceModule()  # discovery contract: obj()
        assert module.metadata.id == "ai.intelligence"

    def test_capability_strings_valid(self):
        from omar_core.module import CAPABILITY_RE

        for cap in AIIntelligenceModule.metadata.capabilities:
            assert CAPABILITY_RE.match(cap), cap

    def test_no_global_state_between_instances(self):
        m1 = AIIntelligenceModule()
        m2 = AIIntelligenceModule()
        assert m1 is not m2
        m1._context = None
        assert m2._context is None


class TestLifecycle:
    def test_start_registers_all_services(self):
        engine = make_engine()
        try:
            for sid in (
                "ai.inference", "ai.providers", "ai.router", "ai.prompts",
                "ai.context", "ai.budget", "ai.cache", "ai.monitor",
                "ai.orchestration",
            ):
                assert engine.has_service(sid), sid
        finally:
            engine.stop()

    def test_services_typed_via_interface(self):
        engine = make_engine()
        try:
            assert isinstance(engine.get_service("ai.inference"),
                              InferenceService)
            assert isinstance(engine.get_service("ai.router"),
                              ModelRouter)
            assert isinstance(engine.get_service("ai.prompts"),
                              PromptManager)
            assert isinstance(engine.get_service("ai.context"),
                              ContextManager)
        finally:
            engine.stop()

    def test_lifecycle_events_emitted_in_order(self):
        from tests.ai_utils import engine_with_events

        engine, captured = engine_with_events()
        try:
            topics = [t for t, _ in captured]
            assert "ai.inference.started" in topics
            assert "ai.inference.activated" in topics
        finally:
            engine.stop()
        topics = [t for t, _ in captured]
        assert "ai.inference.stopped" in topics

    def test_stop_releases_providers(self):
        engine = make_engine()
        registry = engine.get_service("ai.providers")
        engine.stop()
        # after stop the registry is closed (module dropped its graph)
        assert len(registry) == 0

    def test_restart_rebuilds_fresh_state(self):
        engine = make_engine()
        try:
            inf = inference(engine)
            inf.complete(general("warmup"))
            snap_before = inf.status()["monitor"]["requests_total"]
            assert snap_before >= 1
        finally:
            engine.stop()

        engine.restart()
        try:
            inf2 = inference(engine)
            snap = inf2.status()["monitor"]
            assert snap["requests_total"] == 0  # fresh state
            assert inf2.complete(general("after restart")).text
        finally:
            engine.stop()

    def test_suspend_resume_cycle(self):
        engine = make_engine()
        try:
            engine.suspend_module("ai.intelligence", "test suspend")
            engine.resume_module("ai.intelligence")
            assert inference(engine).complete(general()).text
        finally:
            engine.stop()

    def test_health_ok_with_mock(self):
        engine = make_engine()
        try:
            mh = engine.modules.module_health()["ai.intelligence"]
            assert mh.status is HealthStatus.OK
            assert "1/1" in mh.message
            assert mh.details["providers_available"] == 1
        finally:
            engine.stop()

    def test_health_degraded_without_providers(self):
        engine = make_engine({"providers": []})
        try:
            mh = engine.modules.module_health()["ai.intelligence"]
            assert mh.status is HealthStatus.DEGRADED
            assert "provider" in mh.message.lower()
        finally:
            engine.stop()

    def test_health_never_raises_when_service_broken(self):
        engine = make_engine()
        try:
            inf = inference(engine)

            def boom():
                raise RuntimeError("status exploded")

            inf.status = boom  # type: ignore[method-assign]
            mh = engine.modules.module_health()["ai.intelligence"]
            assert mh.status is HealthStatus.DEGRADED
            assert "health inspection failed" in mh.message
        finally:
            engine.stop()

    def test_engine_health_report_includes_ai(self):
        engine = make_engine()
        try:
            report = engine.health()
            blob = str(report.as_dict())
            assert "module.ai.intelligence" in blob
        finally:
            engine.stop()


class TestExternalFailureIsolation:
    def test_provider_exception_never_crashes_engine(self):
        cfg = {
            "providers": [
                {"id": "boom", "kind": "mock",
                 "models": ["mock-standard"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("kaput", context={})},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "retry": {"max_attempts": 1},
            "routing": {"allow_fallback": False},
        }
        engine = make_engine(cfg)
        try:
            for i in range(3):
                with pytest.raises(Exception):
                    inference(engine).complete(
                        ChatRequest.of(f"x{i}", model="mock-standard")
                    )
            assert engine.state.value in ("RUNNING", "DEGRADED")
            # core services still work after AI provider failures
            assert engine.get_service("ai.budget") is not None
            report = engine.health()
            assert report is not None
        finally:
            engine.stop()

    def test_failed_module_keeps_core_running(self):
        cfg = {"modules": {"ai.intelligence": {
            "providers": [{"id": "bad", "kind": "mock",
                           "totally_bogus": 1}],
        }}}
        engine = CoreEngine(cfg)
        engine.register_module(AIIntelligenceModule())
        report = engine.start()
        # core survives module init failure
        assert engine.state.value in ("RUNNING", "DEGRADED")
        assert report is not None
        engine.stop()

    def test_multiple_engines_do_not_share_state(self):
        e1 = make_engine()
        e2 = make_engine()
        try:
            inf1 = inference(e1)
            inf2 = inference(e2)
            inf1.complete(general("only in engine one"))
            s1 = inf1.status()["monitor"]["requests_total"]
            s2 = inf2.status()["monitor"]["requests_total"]
            assert s1 >= 1
            assert s2 == 0
            b1 = e1.get_service("ai.budget").snapshot()
            b2 = e2.get_service("ai.budget").snapshot()
            assert b1["total_requests"] >= 1
            assert b2["total_requests"] == 0
            c1 = e1.get_service("ai.cache")
            c2 = e2.get_service("ai.cache")
            assert c1.size >= 0 and c2.size == 0
        finally:
            e1.stop()
            e2.stop()

    def test_two_engines_same_module_class(self):
        e1 = make_engine()
        e2 = make_engine()
        try:
            assert (
                e1.get_service("ai.inference")
                is not e2.get_service("ai.inference")
            )
        finally:
            e1.stop()
            e2.stop()


class TestEventIntegration:
    def test_request_lifecycle_events(self):
        from tests.ai_utils import engine_with_events

        engine, captured = engine_with_events()
        try:
            inference(engine).complete(general("eventful"))
            topics = [t for t, _ in captured]
            assert "ai.request.started" in topics
            assert "ai.request.completed" in topics
            assert "ai.route.decided" in topics
        finally:
            engine.stop()

    def test_event_payloads_redacted_and_bounded(self):
        from tests.ai_utils import engine_with_events

        engine, captured = engine_with_events()
        try:
            inference(engine).complete(general("payload check"))
            for topic, payload in captured:
                assert isinstance(payload, dict)
                # events never carry full prompt text
                assert "messages" not in payload
        finally:
            engine.stop()

    def test_failure_events(self):
        from tests.ai_utils import engine_with_events

        cfg = {
            "providers": [
                {"id": "f", "kind": "mock", "models": ["mock-standard"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("nope", context={})},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "retry": {"max_attempts": 1},
            "routing": {"allow_fallback": False},
        }
        engine, captured = engine_with_events(cfg)
        try:
            with pytest.raises(Exception):
                inference(engine).complete(
                    ChatRequest.of("will fail", model="mock-standard")
                )
            topics = [t for t, _ in captured]
            assert "ai.request.failed" in topics
        finally:
            engine.stop()


class TestServiceDiscoveryPatterns:
    def test_service_owner_is_ai_intelligence(self):
        engine = make_engine()
        try:
            names = engine.registry.names(owner="ai.intelligence")
            assert "ai.inference" in names
            assert all(n.startswith("ai.") for n in names)
        finally:
            engine.stop()

    def test_other_module_can_resolve_ai_services(self):
        from omar_core import Module, ModuleHealth, ModuleMetadata

        resolved: dict = {}

        class ConsumerModule(Module):
            metadata = ModuleMetadata(
                id="demo.consumer",
                name="Consumer",
                version="1.0.0",
                dependencies=(
                    DependencySpec(
                        name="ai.inference",
                        kind=DependencyKind.SERVICE,
                    ),
                ),
            )

            def __init__(self) -> None:
                self.ctx = None

            def initialize(self, context) -> None:
                self.ctx = context
                resolved["inference"] = context.resolve("ai.inference")

            def health(self) -> ModuleHealth:
                return ModuleHealth()

        engine = make_engine(register=[ConsumerModule()])
        try:
            assert isinstance(resolved["inference"], InferenceService)
            result = resolved["inference"].complete(general("via DI"))
            assert result.text
            assert engine.module_state("demo.consumer").value == "ACTIVE"
        finally:
            engine.stop()

    def test_plan_is_ok_with_ai_module(self):
        engine = make_engine()
        try:
            plan = engine.plan()
            assert plan.ok is True
            assert not plan.missing_required
            assert "ai.inference" in engine.registry.names()
        finally:
            engine.stop()


class TestCoreRegressionGuard:
    """Phase 1.1 surface remains untouched by Phase 1.2."""

    def test_core_public_api_still_exported(self):
        import omar_core

        for name in (
            "CoreEngine", "Module", "ModuleMetadata", "ModuleContext",
            "EventBus", "ServiceRegistry", "Config", "HealthStatus",
            "ModuleHealth", "DependencySpec", "DependencyKind",
        ):
            assert hasattr(omar_core, name), name

    def test_core_version_unchanged(self):
        import omar_core

        assert omar_core.__version__ == "1.0.0"

    def test_ai_module_lives_outside_core(self):
        import pathlib

        import omar_core

        core_dir = pathlib.Path(omar_core.__file__).parent
        assert not (core_dir / "ai").exists()  # no AI code in core
        assert "omar_ai" not in dir(omar_core)  # core does not import ai
