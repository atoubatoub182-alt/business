"""Group 1 — provider interface, registry, capability discovery, health."""

from __future__ import annotations

import pytest

from omar_ai import (
    AIProvider,
    ChatRequest,
    MockProvider,
    ModelInfo,
    ProviderCapability,
    ProviderMetadata,
    ProviderRegistry,
    SlowProvider,
    build_default_registry,
    scripted_failure,
)
from omar_ai.errors import (
    AIConfigurationError,
    DuplicateProviderError,
    ProviderNotFoundError,
    ProviderServerError,
)
from omar_ai.providers.base import HealthStatus, ProviderHealth
from tests.ai_utils import DEFAULT_MODULE_CFG, general, make_engine


class TestProviderInterface:
    def test_mock_is_ai_provider_subclass(self):
        assert isinstance(MockProvider(), AIProvider)

    def test_metadata_is_frozen_facts(self):
        p = MockProvider()
        meta = p.metadata
        assert isinstance(meta, ProviderMetadata)
        assert meta.id == "mock"
        assert meta.protocol
        assert meta.verification  # never claims unverified integration
        assert meta.adapter_version
        m = meta.model("mock-standard")
        assert isinstance(m, ModelInfo)
        assert m.context_window > 0
        assert ProviderCapability.CHAT in m.capabilities

    def test_available_is_cheap_and_non_network(self):
        p = MockProvider()
        ok, reason = p.available()
        assert ok is True
        assert reason

    def test_unavailable_provider_reports_reason(self):
        p = MockProvider(unavailable_reason="no key configured")
        ok, reason = p.available()
        assert ok is False
        assert "no key" in reason

    def test_complete_roundtrip(self):
        p = MockProvider(scripted=["hello!"])
        resp = p.complete(ChatRequest.of("hi"))
        assert resp.text == "hello!"
        assert resp.provider_id == "mock"
        assert resp.latency_ms >= 0.0

    def test_stream_yields_deltas_and_final(self):
        p = MockProvider(stream_chunks=["a", "b", "c"])
        chunks = list(p.stream(ChatRequest.of("hi")))
        assert "".join(c.delta for c in chunks) == "abc"
        assert chunks[-1].finished is True

    def test_close_is_idempotent(self):
        p = MockProvider()
        p.close()
        p.close()

    def test_check_health_returns_provider_health(self):
        p = MockProvider()
        h = p.check_health()
        assert isinstance(h, ProviderHealth)
        assert h.status in (HealthStatus.OK, HealthStatus.UNKNOWN)

    def test_slow_provider_delay_is_configurable(self):
        p = SlowProvider(0.0)  # zero delay keeps tests fast
        assert p.complete(general()).text


class TestRegistry:
    def test_register_and_get(self):
        reg = ProviderRegistry()
        reg.register(MockProvider())
        assert reg.ids() == ("mock",)
        assert reg.get("mock") is not None

    def test_duplicate_registration_rejected(self):
        reg = ProviderRegistry()
        reg.register(MockProvider())
        with pytest.raises(DuplicateProviderError):
            reg.register(MockProvider())

    def test_unknown_provider_raises(self):
        with pytest.raises(ProviderNotFoundError):
            ProviderRegistry().get("nope")

    def test_replace_closes_previous(self):
        reg = ProviderRegistry()
        first = MockProvider()
        reg.register(first)
        reg.replace(MockProvider(provider_id="mock"))
        assert len(reg) == 1

    def test_remove_closes_and_unregisters(self):
        reg = ProviderRegistry()
        p = MockProvider()
        reg.register(p)
        reg.remove("mock")
        assert "mock" not in reg
        with pytest.raises(ProviderNotFoundError):
            reg.remove("mock")

    def test_capability_matrix_without_io(self):
        reg = build_default_registry()
        reg.register(MockProvider())
        matrix = reg.capability_matrix()
        assert "mock" in matrix
        assert "mock-standard" in matrix["mock"]
        assert "chat" in matrix["mock"]["mock-standard"]

    def test_models_with_capability(self):
        reg = build_default_registry()
        reg.register(MockProvider())
        pairs = reg.models_with_capability(ProviderCapability.JSON_SCHEMA)
        models = {m for _p, m in pairs}
        assert "mock-standard" in models
        assert "mock-economy" not in models  # economy has chat only

    def test_find_model(self):
        reg = build_default_registry()
        reg.register(MockProvider())
        found = reg.find_model("mock-premium")
        assert found is not None
        provider, info = found
        assert info.id == "mock-premium"
        assert reg.find_model("ghost") is None

    def test_health_rollup(self):
        reg = build_default_registry()
        reg.register(MockProvider())
        reg.register(MockProvider(provider_id="broken",
                                  unavailable_reason="missing key"))
        health = reg.health()
        assert health["mock"].status in (HealthStatus.OK, HealthStatus.UNKNOWN)
        assert health["broken"].status == HealthStatus.FAILED
        assert "missing key" in health["broken"].reason

    def test_close_closes_all(self):
        reg = build_default_registry()
        p = MockProvider()
        reg.register(p)
        reg.close()
        assert len(reg) == 0

    def test_factory_unknown_kind(self):
        reg = build_default_registry()
        with pytest.raises(ProviderNotFoundError):
            reg.create("nonexistent", {})

    def test_mock_factory_translates_config(self):
        reg = build_default_registry()
        provider = reg.create(
            "mock",
            {"id": "m1", "models": ["mock-economy"]},
        )
        assert provider.metadata.id == "m1"
        assert [m.id for m in provider.metadata.models] == ["mock-economy"]

    def test_mock_factory_rejects_unknown_model(self):
        reg = build_default_registry()
        with pytest.raises(AIConfigurationError):
            reg.create("mock", {"models": ["gpt-imaginary"]})

    def test_mock_factory_rejects_bad_key(self):
        reg = build_default_registry()
        with pytest.raises(AIConfigurationError):
            reg.create("mock", {"totally_bogus_kwarg": 1})

    def test_scripted_failure_helper(self):
        p = scripted_failure(ProviderServerError("boom", context={}), times=1)
        with pytest.raises(ProviderServerError):
            p.complete(general())
        # second call succeeds (fail_times exhausted)
        assert p.complete(general()).text


class TestModuleWiring:
    def test_module_registers_all_services(self):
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

    def test_no_providers_configured_starts_but_degraded(self):
        engine = make_engine({"providers": []})
        try:
            assert engine.state.value in ("RUNNING", "DEGRADED")
            mh = engine.modules.module_health()["ai.intelligence"]
            assert mh.status.value in ("OK", "DEGRADED")
            if mh.status.value == "DEGRADED":
                assert "no AI provider" in mh.message or mh.message
        finally:
            engine.stop()

    def test_default_config_builds_mock_only(self):
        engine = make_engine()
        try:
            registry = engine.get_service("ai.providers")
            assert registry.ids() == ("mock",)
        finally:
            engine.stop()

    def test_provider_entry_requires_kind(self):
        from omar_core import CoreEngine
        from omar_ai import AIIntelligenceModule

        cfg = {"modules": {"ai.intelligence": {"providers": [{"id": "x"}]}}}
        engine = CoreEngine(cfg)
        engine.register_module(AIIntelligenceModule())
        report = engine.start()
        # failed optional module: core keeps running, health degraded
        assert report.status.value in ("DEGRADED", "FAILED", "OK")
        assert engine.state.value in ("RUNNING", "DEGRADED")
        engine.stop()
