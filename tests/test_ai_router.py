"""Group 3 — model router: task/complexity/quality/cost/policy routing."""

from __future__ import annotations

import pytest

from omar_ai import (
    ChatRequest,
    Complexity,
    MockProvider,
    ModelInfo,
    QualityTier,
    TaskType,
    build_default_registry,
)
from omar_ai.errors import NoCandidateError, RoutingError
from omar_ai.providers.base import ProviderCapability
from omar_ai.router import ModelRouter, RoutePolicy
from omar_ai.types import RouteDecision
from tests.ai_utils import DEFAULT_MODULE_CFG, general, inference, make_engine


def registry_with(*providers) -> object:
    reg = build_default_registry()
    for p in providers:
        reg.register(p)
    return reg


def three_tier_registry():
    return registry_with(
        MockProvider(
            provider_id="m",
            models=[
                ModelInfo(
                    id="eco",
                    display_name="Eco",
                    context_window=8_000,
                    max_output_tokens=1_024,
                    capabilities=(ProviderCapability.CHAT,),
                    input_per_mtok=0.1,
                    output_per_mtok=0.2,
                ),
                ModelInfo(
                    id="std",
                    display_name="Std",
                    context_window=32_000,
                    max_output_tokens=4_096,
                    capabilities=(
                        ProviderCapability.CHAT,
                        ProviderCapability.JSON_SCHEMA,
                    ),
                    input_per_mtok=1.0,
                    output_per_mtok=2.0,
                ),
                ModelInfo(
                    id="pre",
                    display_name="Pre",
                    context_window=128_000,
                    max_output_tokens=8_192,
                    capabilities=(
                        ProviderCapability.CHAT,
                        ProviderCapability.JSON_SCHEMA,
                        ProviderCapability.REASONING_EFFORT,
                    ),
                    input_per_mtok=10.0,
                    output_per_mtok=30.0,
                ),
            ],
        )
    )


class TestScoredRouting:
    def make_router(self, **policy_kw) -> ModelRouter:
        router = ModelRouter(RoutePolicy(**policy_kw))
        router.annotate_model("eco", tier=QualityTier.ECONOMY)
        router.annotate_model("std", tier=QualityTier.STANDARD)
        router.annotate_model("pre", tier=QualityTier.PREMIUM)
        return router

    def test_low_complexity_prefers_economy(self):
        router = self.make_router()
        decision, _ = router.route(
            general(complexity=Complexity.LOW), three_tier_registry()
        )
        assert decision.model == "eco"

    def test_medium_complexity_prefers_standard(self):
        router = self.make_router()
        decision, _ = router.route(
            general(complexity=Complexity.MEDIUM), three_tier_registry()
        )
        assert decision.model == "std"

    def test_high_complexity_prefers_premium(self):
        router = self.make_router()
        decision, _ = router.route(
            ChatRequest.of(
                "hard problem",
                task_type=TaskType.REASON,
                complexity=Complexity.HIGH,
            ),
            three_tier_registry(),
        )
        assert decision.model == "pre"

    def test_classify_never_needs_premium(self):
        router = self.make_router()
        decision, _ = router.route(
            ChatRequest.of(
                "label this",
                task_type=TaskType.CLASSIFY,
                complexity=Complexity.HIGH,
            ),
            three_tier_registry(),
        )
        assert decision.model == "eco"

    def test_cost_preference_picks_cheaper_when_tiers_tie(self):
        router = self.make_router(prefer="cost")
        decision, _ = router.route(
            general(complexity=Complexity.MEDIUM), three_tier_registry()
        )
        # std required for MEDIUM; cost preference cannot downgrade
        # below requirement but must not pick premium
        assert decision.model == "std"

    def test_explicit_model_wins(self):
        router = self.make_router()
        decision, _ = router.route(
            general(model="pre"), three_tier_registry()
        )
        assert decision.model == "pre"
        assert "explicit" in decision.reason

    def test_explicit_unknown_model_raises(self):
        router = self.make_router()
        with pytest.raises(NoCandidateError):
            router.route(general(model="ghost"), three_tier_registry())

    def test_route_decision_carries_metadata(self):
        router = self.make_router()
        decision, candidates = router.route(
            general(), three_tier_registry()
        )
        assert isinstance(decision, RouteDecision)
        assert decision.candidates_considered == len(candidates) == 3
        assert decision.fallback_chain  # other candidates available
        assert decision.estimated_cost_usd is not None
        d = decision.as_dict()
        assert d["provider"] == "m"
        assert "quality_tier" in d


class TestPolicy:
    def test_allowed_models_restricts(self):
        router = ModelRouter(RoutePolicy(allowed_models=("std",)))
        router.annotate_model("std", tier=QualityTier.STANDARD)
        decision, candidates = router.route(general(), three_tier_registry())
        assert decision.model == "std"
        assert [c.model for c in candidates] == ["std"]

    def test_allowed_providers_restricts(self):
        reg = registry_with(
            MockProvider(provider_id="a"),
            MockProvider(provider_id="b"),
        )
        router = ModelRouter(RoutePolicy(allowed_providers=("b",)))
        decision, _ = router.route(general(), reg)
        assert decision.provider_id == "b"

    def test_max_cost_per_request_filters(self):
        router = ModelRouter(
            RoutePolicy(max_cost_per_request_usd=0.001)
        )
        router.annotate_model("pre", tier=QualityTier.PREMIUM,
                              est_cost_usd=0.05)
        router.annotate_model("std", tier=QualityTier.STANDARD,
                              est_cost_usd=0.02)
        router.annotate_model("eco", tier=QualityTier.ECONOMY,
                              est_cost_usd=0.0001)
        decision, _ = router.route(general(), three_tier_registry())
        # expensive models filtered out by the per-request cap
        assert decision.model == "eco"

    def test_assignments_route_by_task(self):
        router = ModelRouter(
            RoutePolicy(assignments={"classify": "m/pre"})
        )
        decision, _ = router.route(
            ChatRequest.of("x", task_type=TaskType.CLASSIFY),
            three_tier_registry(),
        )
        assert decision.model == "pre"
        assert "assignment" in decision.reason

    def test_assignment_with_disallowed_model_falls_through(self):
        router = ModelRouter(
            RoutePolicy(
                assignments={"classify": "m/pre"},
                allowed_models=("std", "eco"),
            )
        )
        router.annotate_model("std", tier=QualityTier.STANDARD)
        router.annotate_model("eco", tier=QualityTier.ECONOMY)
        decision, _ = router.route(
            ChatRequest.of("x", task_type=TaskType.CLASSIFY),
            three_tier_registry(),
        )
        assert decision.model in ("std", "eco")

    def test_schema_request_requires_capability(self):
        router = ModelRouter()
        router.annotate_model("eco", tier=QualityTier.ECONOMY)
        router.annotate_model("std", tier=QualityTier.STANDARD)
        router.annotate_model("pre", tier=QualityTier.PREMIUM)
        schema = {"type": "object", "properties": {}}
        decision, candidates = router.route(
            general(json_schema=schema), three_tier_registry()
        )
        assert all(c.model != "eco" for c in candidates)  # chat-only
        assert decision.model in ("std", "pre")

    def test_no_candidates_raises_with_context(self):
        router = ModelRouter(RoutePolicy(allowed_models=("ghost",)))
        with pytest.raises(NoCandidateError) as ei:
            router.route(general(), three_tier_registry())
        assert "ghost" in str(ei.value) or ei.value.context

    def test_unavailable_provider_excluded(self):
        reg = registry_with(
            MockProvider(provider_id="down",
                         unavailable_reason="key missing"),
            MockProvider(provider_id="up"),
        )
        router = ModelRouter()
        decision, _ = router.route(general(), reg)
        assert decision.provider_id == "up"


class TestFallbackChain:
    def test_fallback_chain_orders_by_score(self):
        router = ModelRouter()
        router.annotate_model("pre", tier=QualityTier.PREMIUM)
        router.annotate_model("std", tier=QualityTier.STANDARD)
        router.annotate_model("eco", tier=QualityTier.ECONOMY)
        decision, _ = router.route(
            general(complexity=Complexity.HIGH), three_tier_registry()
        )
        assert decision.model == "pre"
        chain_models = [m for _p, m in decision.fallback_chain]
        assert "std" in chain_models and "eco" in chain_models
        # highest-scoring fallback first
        assert chain_models[0] == "std"

    def test_allow_fallback_false_empties_chain(self):
        router = ModelRouter(RoutePolicy(allow_fallback=False))
        router.annotate_model("pre", tier=QualityTier.PREMIUM)
        decision, _ = router.route(general(), three_tier_registry())
        assert decision.fallback_chain == ()

    def test_fallback_decision_marks_degraded_on_tier_change(self):
        router = ModelRouter()
        primary = RouteDecision(
            provider_id="m",
            model="pre",
            quality_tier=QualityTier.PREMIUM,
            reason="primary",
            estimated_cost_usd=0.01,
        )
        candidates = [
            type("C", (), {
                "provider_id": "m", "model": "eco",
                "quality_tier": QualityTier.ECONOMY, "score": 1.0,
                "estimated_cost_usd": 0.0001, "avg_latency_ms": 0.0,
                "reason_parts": (),
            })(),
        ]
        nxt = router.fallback_decision(
            primary, "pre", candidates, failure_reason="HTTP 500"
        )
        assert nxt is not None
        assert nxt.degraded is True
        assert nxt.used_fallback is True
        assert nxt.model == "eco"
        assert "HTTP 500" in nxt.reason

    def test_fallback_decision_respects_allow_fallback(self):
        router = ModelRouter(RoutePolicy(allow_fallback=False))
        primary = RouteDecision(
            provider_id="m", model="pre",
            quality_tier=QualityTier.PREMIUM, reason="p",
        )
        assert (
            router.fallback_decision(primary, "pre", [], failure_reason="x")
            is None
        )


class TestLiveRouterThroughModule:
    def test_engine_router_picks_expected_tiers(self):
        engine = make_engine(DEFAULT_MODULE_CFG)
        try:
            inf = inference(engine)
            low = inf.complete(general(complexity=Complexity.LOW))
            mid = inf.complete(general(complexity=Complexity.MEDIUM))
            high = inf.complete(
                ChatRequest.of(
                    "deep", task_type=TaskType.REASON,
                    complexity=Complexity.HIGH,
                )
            )
            assert low.model == "mock-economy"
            assert mid.model == "mock-standard"
            assert high.model == "mock-premium"
        finally:
            engine.stop()

    def test_route_recorded_in_monitor(self):
        engine = make_engine()
        try:
            inf = inference(engine)
            inf.complete(general())
            routes = inf.status()["monitor"]["recent_routes"]
            assert routes
            assert routes[-1]["correlation_id"]
        finally:
            engine.stop()
