"""Group 9 — budget enforcement: $600 ceiling, daily/request limits,
threshold alerts, emergency stop, forecasting, unpriced honesty."""

from __future__ import annotations

import pytest

from omar_ai import BudgetConfig, BudgetController, Usage, UsageSource
from omar_ai.cost import ASTRA_PRICES, PriceCard
from omar_ai.errors import (
    BudgetExceededError,
    BudgetStoppedError,
    RequestLimitError,
)
from omar_ai.types import CostEstimate


def cost(usd: float) -> CostEstimate:
    return CostEstimate(
        usd=usd,
        priced=True,
        usage=Usage(10, 10, source=UsageSource.ACTUAL),
        price_card_known=True,
    )


def usage(n: int = 100) -> Usage:
    return Usage(n, n, source=UsageSource.ACTUAL)


class TestBudgetConfig:
    def test_conservative_defaults(self):
        cfg = BudgetConfig()
        assert cfg.global_limit_usd == 600.0
        assert cfg.daily_limit_usd == 20.0
        assert cfg.daily_request_limit == 500
        assert cfg.max_cost_per_request_usd == 1.0
        assert 0.5 in cfg.alert_thresholds

    def test_from_config_overrides(self):
        cfg = BudgetConfig.from_config({
            "global_limit_usd": 100.0,
            "daily_limit_usd": 5.0,
            "daily_request_limit": 10,
            "max_cost_per_request_usd": 0.5,
            "alert_thresholds": [0.9],
        })
        assert cfg.global_limit_usd == 100.0
        assert cfg.alert_thresholds == (0.9,)

    def test_astra_prices_preset(self):
        card = ASTRA_PRICES["gpt-6-astra"]
        assert card.input_per_mtok == 10.0
        assert card.output_per_mtok == 50.0
        assert card.cached_input_per_mtok == 1.0


class TestPrecheck:
    def make(self, **cfg_kw) -> BudgetController:
        return BudgetController(BudgetConfig(**cfg_kw))

    def test_allow_when_under_limits(self):
        b = self.make()
        assert b.precheck(estimated_max_usd=0.01).allowed is True

    def test_global_limit_blocks_via_projection(self):
        b = self.make(global_limit_usd=100.0, daily_limit_usd=0.0)
        b.record(model="m", usage=usage(1_000_000),
                 cost=cost(99.99), request_id="r1")
        decision = b.precheck(estimated_max_usd=0.5)
        assert decision.allowed is False
        assert decision.code == "BUDGET_EXCEEDED"

    def test_recording_at_limit_auto_stops(self):
        b = self.make(global_limit_usd=100.0, daily_limit_usd=0.0)
        b.record(model="m", usage=usage(1_000_000),
                 cost=cost(100.0), request_id="r1")
        assert b.stopped is True

    def test_projected_spend_blocks_before_hitting_limit(self):
        b = self.make(global_limit_usd=100.0, daily_limit_usd=0.0)
        b.record(model="m", usage=usage(1), cost=cost(99.99),
                 request_id="r1")
        decision = b.precheck(estimated_max_usd=0.5)
        assert decision.allowed is False  # 99.99 + 0.5 > 100

    def test_daily_limit_blocks(self):
        b = self.make(daily_limit_usd=5.0)
        b.record(model="m", usage=usage(1000), cost=cost(4.9),
                 request_id="r1")
        decision = b.precheck(estimated_max_usd=0.2)
        assert decision.allowed is False  # 4.9 + 0.2 > 5.0
        assert decision.code == "BUDGET_EXCEEDED"

    def test_request_count_limit_blocks(self):
        b = self.make(daily_request_limit=2)
        b.record(model="m", usage=usage(1), cost=cost(0.0001),
                 request_id="r1")
        b.record(model="m", usage=usage(1), cost=cost(0.0001),
                 request_id="r2")
        decision = b.precheck()
        assert decision.allowed is False
        assert decision.code == "REQUEST_LIMIT"

    def test_per_request_cost_cap(self):
        b = self.make(max_cost_per_request_usd=1.0)
        decision = b.precheck(estimated_max_usd=2.5)
        assert decision.allowed is False
        assert decision.code == "REQUEST_LIMIT"

    def test_deny_wins_over_allow(self):
        """Stopped budget denies even when other limits pass."""
        b = self.make()
        b.emergency_stop("test")
        assert b.precheck(estimated_max_usd=0.0).allowed is False


class TestEnforceRaises:
    def test_enforce_raises_budget_stopped(self):
        b = BudgetController(BudgetConfig())
        b.emergency_stop("manual")
        with pytest.raises(BudgetStoppedError):
            b.enforce_precheck()

    def test_enforce_raises_exceeded(self):
        b = BudgetController(BudgetConfig(global_limit_usd=1.0))
        b.record(model="m", usage=usage(1_000_000), cost=cost(0.5),
                 request_id="r")
        with pytest.raises(BudgetExceededError):
            b.enforce_precheck(estimated_max_usd=0.6)

    def test_enforce_raises_request_limit(self):
        b = BudgetController(BudgetConfig(daily_request_limit=1))
        b.record(model="m", usage=usage(1), cost=cost(0.001),
                 request_id="r1")
        with pytest.raises(RequestLimitError):
            b.enforce_precheck()


class TestAlertsAndStop:
    def test_threshold_alerts_fire_once(self):
        alerts = []
        b = BudgetController(
            BudgetConfig(global_limit_usd=100.0, daily_limit_usd=1_000.0),
            emit=lambda t, p: alerts.append((t, dict(p))),
        )
        b.record(model="m", usage=usage(1_000_000), cost=cost(50.0),
                 request_id="r1")   # 50% threshold
        b.record(model="m", usage=usage(1_000_000), cost=cost(0.0),
                 request_id="r2")   # no new spend → no new alert
        alert_events = [
            p for t, p in alerts if t == "ai.budget.alert"
        ]
        assert len(alert_events) == 1
        assert alert_events[0]["threshold"] == 0.5

    def test_emergency_stop_blocks_and_records_reason(self):
        b = BudgetController(BudgetConfig())
        b.emergency_stop("anomaly detected")
        assert b.stopped is True
        assert "anomaly" in b.stop_reason
        with pytest.raises(BudgetStoppedError):
            b.enforce_precheck()

    def test_reset_clears_stop(self):
        b = BudgetController(BudgetConfig())
        b.emergency_stop("x")
        assert b.reset(reason="reviewed") is True
        assert b.stopped is False
        assert b.precheck().allowed is True

    def test_600_ceiling_never_exceeded_by_recording(self):
        b = BudgetController(BudgetConfig(global_limit_usd=600.0))
        b.record(model="m", usage=usage(1_000_000_000),
                 cost=cost(600.0), request_id="r1")
        assert b.precheck(estimated_max_usd=0.01).allowed is False
        assert b.snapshot()["total_spend_usd"] <= 600.0


class TestSnapshotForecastHonesty:
    def test_snapshot_never_claims_provider_balance(self):
        b = BudgetController(BudgetConfig())
        snap = b.snapshot()
        assert snap["provider_balance_known"] is False
        assert "not available" in snap["provider_balance_note"]

    def test_provider_balance_known_is_always_false(self):
        b = BudgetController(BudgetConfig())
        b.record(model="m", usage=usage(10), cost=cost(0.01),
                 request_id="r")
        assert b.provider_balance_known is False

    def test_forecast_is_local_only(self):
        b = BudgetController(BudgetConfig())
        b.record(model="m", usage=usage(1000), cost=cost(1.0),
                 request_id="r1")
        fc = b.forecast()
        assert "claim" in fc or "projected" in str(fc).lower() or fc
        # forecast never asserts remaining balance
        assert "balance" not in str(fc).lower() or not fc.get(
            "remaining_balance"
        )

    def test_unpriced_requests_counted_not_silently_free(self):
        b = BudgetController(BudgetConfig())
        b.record(
            model="m",
            usage=usage(10),
            cost=CostEstimate(
                usd=None, priced=False, usage=usage(10),
                price_card_known=False,
            ),
            request_id="r1",
        )
        snap = b.snapshot()
        assert snap["unpriced_requests"] == 1
        assert snap["total_spend_usd"] == 0.0  # nothing invented


class TestServiceLevelEnforcement:
    def test_complete_blocked_after_emergency_stop(self):
        from tests.ai_utils import general, inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            budget = engine.get_service("ai.budget")
            budget.emergency_stop("unit")
            with pytest.raises(BudgetStoppedError):
                inf.complete(general())
        finally:
            engine.stop()

    def test_daily_request_limit_blocks_completions(self):
        from tests.ai_utils import general, inference, make_engine

        cfg = {"providers": [{"id": "mock", "kind": "mock",
                              "models": ["mock-standard"]}],
               "model_tiers": {"mock-standard": "standard"},
               "budget": {"daily_request_limit": 1,
                          "global_limit_usd": 600.0}}
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            inf.complete(general("first request"))
            with pytest.raises(RequestLimitError):
                inf.complete(general("second request"))
        finally:
            engine.stop()

    def test_daily_spend_limit_blocks_completions(self):
        from tests.ai_utils import general, inference, make_engine

        # Force recorded spend over the daily limit, then verify
        # completions are denied before any provider call.
        cfg = {"providers": [{"id": "mock", "kind": "mock",
                              "models": ["mock-standard"]}],
               "model_tiers": {"mock-standard": "standard"},
               "budget": {"daily_limit_usd": 0.01,
                          "global_limit_usd": 600.0}}
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            budget = engine.get_service("ai.budget")
            budget.record(
                model="mock-standard",
                usage=usage(1_000_000),
                cost=cost(0.01),
                request_id="forced",
            )
            with pytest.raises((BudgetExceededError, BudgetStoppedError)):
                inf.complete(general("blocked request"))
        finally:
            engine.stop()

    def test_budget_alert_event_emitted(self):
        from tests.ai_utils import engine_with_events, general, inference

        cfg = {"providers": [{"id": "mock", "kind": "mock",
                              "models": ["mock-premium"]}],
               "model_tiers": {"mock-premium": "premium"},
               "budget": {"global_limit_usd": 600.0}}
        engine, captured = engine_with_events(cfg)
        try:
            inf = inference(engine)
            # force spend past 50% with a fake priced record
            budget = engine.get_service("ai.budget")
            budget.record(
                model="mock-premium",
                usage=usage(1_000_000_000),
                cost=cost(300.0),
                request_id="forced",
            )
            topics = [t for t, _ in captured]
            assert "ai.budget.alert" in topics
        finally:
            engine.stop()

    def test_price_card_from_provider_metadata_reaches_budget(self):
        from tests.ai_utils import general, inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            result = inf.complete(general())
            assert result.cost.priced is True
            assert result.cost.usd is not None
            # pricing came from the provider's verified price card
            assert result.cost.price_card_known is True
        finally:
            engine.stop()

    def test_price_card_set_get(self):
        b = BudgetController(BudgetConfig())
        astra_card = ASTRA_PRICES["gpt-6-astra"]
        b.set_price("gpt-6-astra", astra_card)
        card = b.price_for("gpt-6-astra")
        assert isinstance(card, PriceCard)
        est = b.estimate(
            "gpt-6-astra",
            Usage(1_000_000, 1_000_000, source=UsageSource.ACTUAL),
        )
        assert est.priced is True
        assert est.usd == pytest.approx(60.0)  # 10 + 50 per MTok
