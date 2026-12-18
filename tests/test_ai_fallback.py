"""Group 4 — fallback execution: failover, degraded visibility, exhaustion."""

from __future__ import annotations

import pytest

from omar_ai import ChatRequest, Complexity, TaskType
from omar_ai.errors import (
    BudgetStoppedError,
    FallbackExhaustedError,
    ProviderServerError,
)
from tests.ai_utils import engine_with_events, general, inference, make_engine


def failover_cfg(fail_times: int = 99) -> dict:
    return {
        "providers": [
            {
                "id": "primary",
                "kind": "mock",
                "models": ["mock-standard"],
                "fail_times": fail_times,
                "fail_with": ProviderServerError("primary down", context={}),
            },
            {"id": "backup", "kind": "mock", "models": ["mock-economy"]},
        ],
        "model_tiers": {
            "mock-standard": "standard",
            "mock-economy": "economy",
        },
        "retry": {"max_attempts": 2, "base_delay": 0.0,
                  "max_delay": 0.0, "jitter": 0.0},
    }


class TestFallbackExecution:
    def test_fails_over_to_backup_provider(self):
        engine = make_engine(failover_cfg())
        try:
            inf = inference(engine)
            result = inf.complete(
                general(complexity=Complexity.MEDIUM)
            )
            assert result.provider_id == "backup"
            assert result.route.used_fallback is True
        finally:
            engine.stop()

    def test_fallback_is_flagged_degraded_when_tier_changes(self):
        engine = make_engine(failover_cfg())
        try:
            inf = inference(engine)
            result = inf.complete(general(complexity=Complexity.MEDIUM))
            # standard → economy is a quality-tier change
            assert result.route.degraded is True
            assert any(
                "fallback" in w for w in result.warnings
            ), result.warnings
        finally:
            engine.stop()

    def test_fallback_emits_event(self):
        engine, captured = engine_with_events(failover_cfg())
        try:
            inf = inference(engine)
            inf.complete(general(complexity=Complexity.MEDIUM))
            topics = [t for t, _ in captured]
            assert "ai.route.fallback" in topics
            payloads = [
                p for t, p in captured if t == "ai.route.fallback"
            ]
            payload = payloads[-1]
            assert payload["from_model"] == "mock-standard"
            assert payload["to_model"] == "mock-economy"
            assert payload["degraded"] is True
        finally:
            engine.stop()

    def test_success_on_primary_never_falls_back(self):
        engine = make_engine()
        try:
            inf = inference(engine)
            result = inf.complete(general())
            assert result.provider_id == "mock"
            assert result.route.used_fallback is False
            assert result.route.degraded is False
        finally:
            engine.stop()

    def test_all_providers_failing_raises_exhausted(self):
        cfg = {
            "providers": [
                {"id": "a", "kind": "mock", "models": ["mock-standard"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("a down", context={})},
                {"id": "b", "kind": "mock", "models": ["mock-economy"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("b down", context={})},
            ],
            "model_tiers": {"mock-standard": "standard",
                            "mock-economy": "economy"},
            "retry": {"max_attempts": 2, "base_delay": 0.0,
                      "max_delay": 0.0, "jitter": 0.0},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            with pytest.raises(FallbackExhaustedError) as ei:
                inf.complete(general(complexity=Complexity.MEDIUM))
            ctx = ei.value.context
            assert len(ctx["attempts"]) >= 2
            assert "last_error" in ctx
        finally:
            engine.stop()

    def test_fallback_failure_still_recorded_in_monitor(self):
        engine, captured = engine_with_events(
            {
                "providers": [
                    {"id": "a", "kind": "mock",
                     "models": ["mock-standard"], "fail_times": 99,
                     "fail_with": ProviderServerError("x", context={})},
                    {"id": "b", "kind": "mock",
                     "models": ["mock-economy"], "fail_times": 99,
                     "fail_with": ProviderServerError("y", context={})},
                ],
                "model_tiers": {"mock-standard": "standard",
                                "mock-economy": "economy"},
                "retry": {"max_attempts": 1, "base_delay": 0.0,
                          "max_delay": 0.0, "jitter": 0.0},
            }
        )
        try:
            inf = inference(engine)
            with pytest.raises(FallbackExhaustedError):
                inf.complete(general(complexity=Complexity.MEDIUM))
            topics = [t for t, _ in captured]
            assert "ai.request.failed" in topics
            snap = inf.status()["monitor"]
            assert snap["requests_total"] >= 1
            assert snap["statuses"].get("error", 0) >= 1
        finally:
            engine.stop()

    def test_policy_disallowing_fallback_fails_fast(self):
        cfg = failover_cfg()
        cfg["routing"] = {"allow_fallback": False}
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            with pytest.raises(Exception) as ei:
                inf.complete(general(complexity=Complexity.MEDIUM))
            # not an exhaustion of a chain: the single primary failure
            assert "primary down" in str(ei.value) or "fallback" in str(
                ei.value
            ).lower()
        finally:
            engine.stop()

    def test_budget_stop_blocks_before_any_provider_call(self):
        engine = make_engine(failover_cfg())
        try:
            budget = engine.get_service("ai.budget")
            budget.emergency_stop("unit test")
            with pytest.raises(BudgetStoppedError):
                inference(engine).complete(general())
        finally:
            engine.stop()
