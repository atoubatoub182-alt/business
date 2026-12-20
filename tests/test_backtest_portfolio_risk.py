"""Phase 3 Group E/F tests — portfolio accounting, risk metrics,
position sizing (hand-computed numerical correctness)."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from omar_backtest import (AccountingError, Fill, Portfolio,
                           SizingError, beta, calmar, correlation,
                           evaluate_all, expected_shortfall,
                           historical_var, max_drawdown, profit_factor,
                           sharpe, size_position, sortino,
                           total_return, volatility, win_stats)
from omar_backtest.execution import (ExecutionConfig, ExecutionEngine,
                                     ExecutionError, OrderStatus)

D = Decimal


def _fill(side, qty, price, fee="0", ts="2025-01-01T00:00:00+00:00",
          inst="X"):
    return Fill(ts=ts, instrument_id=inst, side=side,
                quantity=D(str(qty)), price=D(str(price)),
                fee=D(str(fee)))


class TestPortfolioAccounting:
    def test_buy_then_sell_realized_pnl(self):
        p = Portfolio(initial_cash=D("10000"))
        p.apply_fill(_fill("buy", 10, 100, fee="5"))
        assert p.cash == D("10000") - 1000 - 5
        pos = p.positions["X"]
        assert pos.quantity == 10
        assert pos.avg_price == 100
        p.apply_fill(_fill("sell", 5, 110, fee="2",
                           ts="2025-01-02T00:00:00+00:00"))
        # realized = (110-100)*5 - 2 = 48
        assert p.positions["X"].realized_pnl == D("48")
        assert p.positions["X"].quantity == 5
        # cash = 8995 + 550 - 2 = 9543
        assert p.cash == D("9543")
        rec = p.reconcile({"X": D("110")})
        assert rec["ok"] is True

    def test_avg_price_weighted(self):
        p = Portfolio(initial_cash=D("100000"))
        p.apply_fill(_fill("buy", 10, 100))
        p.apply_fill(_fill("buy", 10, 120,
                           ts="2025-01-02T00:00:00+00:00"))
        # (10*100 + 10*120)/20 = 110
        assert p.positions["X"].avg_price == D("110")

    def test_sell_exceeds_position_raises(self):
        p = Portfolio(initial_cash=D("10000"))
        with pytest.raises(AccountingError, match="exceeds held"):
            p.apply_fill(_fill("sell", 1, 100))

    def test_negative_cash_raises(self):
        p = Portfolio(initial_cash=D("100"))
        with pytest.raises(AccountingError):
            p.apply_fill(_fill("buy", 10, 100))  # 1000 > 100

    def test_non_simulation_fill_rejected(self):
        p = Portfolio(initial_cash=D("10000"))
        f = _fill("buy", 1, 10)
        f.simulation_mode = "live"
        with pytest.raises(AccountingError, match="simulation"):
            p.apply_fill(f)

    def test_dividend_and_split_math(self):
        p = Portfolio(initial_cash=D("10000"))
        p.apply_fill(_fill("buy", 100, 50))  # 5000 invested
        p.apply_dividend("X", D("0.5"), "2025-02-01T00:00:00+00:00")
        assert p.cash == D("5000") + D("50")
        p.apply_split("X", D("2"), "2025-03-01T00:00:00+00:00")
        pos = p.positions["X"]
        assert pos.quantity == 200
        assert pos.avg_price == D("25")
        # equity at price 25: cash 5050 + 200*25 = 10050
        assert p.equity({"X": D("25")}) == D("10050")

    def test_reconcile_detects_tampering(self):
        p = Portfolio(initial_cash=D("10000"))
        p.apply_fill(_fill("buy", 10, 100))
        p.positions["X"].quantity = D("99")  # corrupt
        with pytest.raises(AccountingError, match="fill history"):
            p.reconcile({"X": D("100")})

    def test_equity_requires_price_for_open_position(self):
        p = Portfolio(initial_cash=D("10000"))
        p.apply_fill(_fill("buy", 1, 100))
        with pytest.raises(AccountingError, match="no price"):
            p.equity({})

    def test_weights_and_exposure(self):
        p = Portfolio(initial_cash=D("10000"))
        p.apply_fill(_fill("buy", 50, 100, inst="A"))
        p.apply_fill(_fill("buy", 25, 100, inst="B",
                           ts="2025-01-02T00:00:00+00:00"))
        prices = {"A": D("100"), "B": D("100")}
        # cash 10000-5000-2500=2500; mv=7500; equity=10000
        assert p.equity(prices) == D("10000")
        assert p.exposure(prices) == D("0.7500")
        w = p.weights(prices)
        assert w["A"] == D("0.500000") and w["B"] == D("0.250000")


class TestRiskMetrics:
    def test_total_return_hand_computed(self):
        m = total_return([100, 110, 105])
        assert m.value == pytest.approx(0.05)

    def test_max_drawdown_hand_computed(self):
        # peak 120 → trough 60 = -50%
        m, dur = max_drawdown([100, 120, 60, 90, 120])
        assert m.value == pytest.approx(-0.5)
        assert dur == 2  # 120→60→90 underwater span (2 periods)

    def test_small_sample_is_unevaluable(self):
        m = sharpe([0.01, 0.02])
        assert m.unevaluable and "only 2" in m.unevaluable_reason
        v = volatility([0.01] * 5)
        assert v.unevaluable
        c = calmar([100, 110, 120])
        assert c.unevaluable

    def test_zero_variance_sharpe_unevaluable(self):
        m = sharpe([0.01] * 30)
        assert m.unevaluable and "zero dispersion" in \
            m.unevaluable_reason

    def test_var_and_es_hand_computed(self):
        rets = [i / 100.0 for i in range(-30, 30)]  # 60 obs
        v = historical_var(rets, 0.95)
        # sorted[-3] at idx=int(0.05*60)=3 → -0.27 → VaR = 0.27
        assert v.value == pytest.approx(0.27, abs=1e-9)
        es = expected_shortfall(rets, 0.95)
        # tail: rets ≤ -0.27 → [-0.30,-0.29,-0.28,-0.27] mean -0.285
        assert es.value == pytest.approx(0.285, abs=1e-9)

    def test_var_small_sample_unevaluable(self):
        assert historical_var([0.01] * 10).unevaluable

    def test_profit_factor(self):
        m = profit_factor([0.02, -0.01, 0.03, -0.02])
        assert m.value == pytest.approx(0.05 / 0.03)
        m2 = profit_factor([0.01, 0.02])
        assert m2.value == float("inf")

    def test_beta_hand_computed(self):
        r = [0.01, 0.02, 0.015, 0.03, 0.02] * 13  # 65
        b = [x * 2 for x in r]
        m = beta(r, b)
        # perfect linear ×2 → beta = cov/var(b) = 0.5
        assert m.value == pytest.approx(0.5, abs=1e-9)

    def test_beta_zero_var_benchmark(self):
        r = [0.01] * 65
        m = beta(r, [0.0] * 65)
        assert m.unevaluable

    def test_correlation_insufficient(self):
        assert correlation([1, 2], [1, 2]).unevaluable
        a = list(range(20))
        m = correlation(a, [0] * 20)
        assert m.unevaluable and "zero variance" in \
            m.unevaluable_reason

    def test_sortino_no_downside_unevaluable(self):
        m = sortino([0.01] * 30)
        assert m.unevaluable

    def test_win_stats(self):
        s = win_stats([0.01, -0.02, 0.03, 0])
        assert s["wins"] == 2 and s["losses"] == 1
        assert s["win_rate"] == pytest.approx(2 / 4)
        assert win_stats([])["win_rate"] is None

    def test_evaluate_all_shape_and_disclaimer(self):
        curve = [100 * (1.001 ** i) for i in range(100)]
        out = evaluate_all(curve)
        assert out["total_return"]["value"] > 0
        assert "not predictions" in out["disclaimer"]
        # every metric dict carries formula + requirement
        for k in ("sharpe", "max_drawdown", "historical_var"):
            assert out[k]["formula"] and out[k]["requirement"]


class TestSizing:
    def test_fixed_allocation_capped_by_max_position(self):
        r = size_position(
            "fixed_allocation", equity=D("10000"), cash=D("10000"),
            price=D("100"),
            params={"allocation_pct": "0.9"},
            portfolio_constraints={"max_position_pct": "0.5"})
        # target 9000 capped to 5000 → qty 50
        assert r.quantity == 50
        assert r.binding_constraint == "max_position_pct"
        assert "capped" in r.reason

    def test_cash_cap_reported(self):
        r = size_position(
            "fixed_allocation", equity=D("10000"), cash=D("1000"),
            price=D("100"),
            params={"allocation_pct": "0.5"},
            portfolio_constraints={})
        assert r.quantity == 10           # 1000 cash / 100
        assert r.binding_constraint == "cash"
        assert "cash" in r.reason

    def test_volatility_target_without_vol_unevaluable(self):
        r = size_position(
            "volatility_target", equity=D("10000"), cash=D("10000"),
            price=D("100"), params={"target_vol": "0.15"}, vol=None)
        assert r.quantity == 0 and not r.feasible
        assert "UNEVALUABLE" in r.reason

    def test_volatility_target_math(self):
        r = size_position(
            "volatility_target", equity=D("10000"), cash=D("10000"),
            price=D("100"), params={"target_vol": "0.20"},
            vol=D("0.10"))
        # notional = 10000 * (0.2/0.1) = 20000 → capped to equity
        assert r.quantity == 100
        assert r.binding_constraint == "max_position_pct"

    def test_risk_budget_math(self):
        r = size_position(
            "risk_budget", equity=D("10000"), cash=D("10000"),
            price=D("50"),
            params={"risk_per_trade": "0.01", "stop_pct": "0.05"})
        # 10000*0.01/0.05 = 2000 → qty 40
        assert r.quantity == 40

    def test_max_positions_reached(self):
        r = size_position(
            "fixed_allocation", equity=D("10000"), cash=D("10000"),
            price=D("100"), params={"allocation_pct": "0.1"},
            weights={"A": D("0.1"), "B": D("0.1"), "C": D("0.1")},
            portfolio_constraints={"max_positions": 3})
        assert r.quantity == 0 and not r.feasible
        assert r.binding_constraint == "max_positions"

    def test_unknown_model_raises(self):
        with pytest.raises(SizingError, match="unknown sizing"):
            size_position("lottery", equity=D("1"), cash=D("1"),
                          price=D("1"), params={})

    def test_equal_weight(self):
        r = size_position(
            "equal_weight", equity=D("10000"), cash=D("10000"),
            price=D("100"), params={"universe_size": "4"},
            weights={})
        # 10000/4 = 2500 → 25 shares
        assert r.quantity == 25


class TestExecution:
    def _engine(self, **over):
        cfg = ExecutionConfig(**over)
        return ExecutionEngine(cfg)

    class Bar:
        def __init__(self, ts, o, h, l, c, v=1_000_000):
            self.ts, self.open, self.high = ts, o, h
            self.low, self.close, self.volume = l, c, v

    def test_market_fill_next_bar_with_costs(self):
        eng = self._engine(slippage_bps=Decimal("10"),
                           fee_bps=Decimal("10"),
                           spread_bps=Decimal("0"))
        o = eng.submit(instrument_id="X", side="buy",
                       quantity=D("10"), ts="2025-01-01T00:00:00+00:00")
        bar = self.Bar("2025-01-02T00:00:00+00:00", 100, 101, 99, 100)
        fills = eng.process_bar(bar, [o])
        assert len(fills) == 1
        # price = 100 + 100*10/10000 = 100.10
        assert fills[0].price == D("100.10")
        # fee = 10 * 100.10 * 10/10000 = 1.001
        assert fills[0].fee == D("1.00100000")
        assert o.status is OrderStatus.FILLED

    def test_buy_limit_not_filled_when_open_above(self):
        eng = self._engine()
        o = eng.submit(instrument_id="X", side="buy",
                       quantity=D("1"), ts="t0",
                       order_type="limit", limit_price=D("95"))
        bar = self.Bar("t1", 100, 102, 96, 101)
        assert eng.process_bar(bar, [o]) == []
        # day order: one failed attempt on the next bar → expired
        assert o.status is OrderStatus.EXPIRED
        assert "day order" in o.reject_reason

    def test_buy_limit_gtc_stays_pending(self):
        eng = self._engine()
        o = eng.submit(instrument_id="X", side="buy",
                       quantity=D("1"), ts="t0", tif="gtc",
                       order_type="limit", limit_price=D("95"))
        bar = self.Bar("t1", 100, 102, 96, 101)
        assert eng.process_bar(bar, [o]) == []
        assert o.status is OrderStatus.PENDING

    def test_buy_limit_filled_when_low_crosses(self):
        eng = self._engine(slippage_bps=Decimal("0"),
                           spread_bps=Decimal("0"))
        o = eng.submit(instrument_id="X", side="buy",
                       quantity=D("1"), ts="t0",
                       order_type="limit", limit_price=D("95"))
        bar = self.Bar("t1", 100, 102, 94, 96)
        fills = eng.process_bar(bar, [o])
        assert fills and fills[0].price == D("95")

    def test_stop_order_triggers(self):
        eng = self._engine(slippage_bps=Decimal("0"),
                           spread_bps=Decimal("0"))
        o = eng.submit(instrument_id="X", side="sell",
                       quantity=D("1"), ts="t0",
                       order_type="stop", stop_price=D("90"))
        bar = self.Bar("t1", 100, 101, 89, 90)
        fills = eng.process_bar(bar, [o])
        assert fills and fills[0].side == "sell"

    def test_partial_fill_then_day_expiry(self):
        eng = self._engine(volume_limit_pct=Decimal("0.05"),
                           allow_partial=True)
        o = eng.submit(instrument_id="X", side="buy",
                       quantity=D("100"), ts="t0")
        bar = self.Bar("t1", 10, 10, 10, 10, v=100)  # cap = 5
        fills = eng.process_bar(bar, [o])
        assert len(fills) == 1 and fills[0].quantity == D("5")
        # partial fill then day-order expiry of the remainder —
        # both happen within this next-bar attempt
        assert o.status is OrderStatus.EXPIRED
        assert o.filled_qty == D("5")
        assert o.reject_reason == "day order expired"

    def test_reject_when_partial_disabled(self):
        eng = self._engine(volume_limit_pct=Decimal("0.05"),
                           allow_partial=False)
        o = eng.submit(instrument_id="X", side="buy",
                       quantity=D("100"), ts="t0")
        bar = self.Bar("t1", 10, 10, 10, 10, v=100)
        eng.process_bar(bar, [o])
        assert o.status is OrderStatus.REJECTED
        assert "volume limit" in o.reject_reason

    def test_invalid_transition_raises(self):
        eng = self._engine()
        o = eng.submit(instrument_id="X", side="buy",
                       quantity=D("1"), ts="t0")
        bar = self.Bar("t1", 10, 10, 10, 10, v=10)
        eng.process_bar(bar, [o])
        assert o.status is OrderStatus.FILLED
        with pytest.raises(ExecutionError, match="illegal"):
            o.transition(OrderStatus.CANCELLED)

    def test_cancel(self):
        eng = self._engine()
        o = eng.submit(instrument_id="X", side="buy",
                       quantity=D("1"), ts="t0")
        eng.cancel(o.order_id, ts="t1")
        assert o.status is OrderStatus.CANCELLED
        bar = self.Bar("t2", 10, 10, 10, 10)
        assert eng.process_bar(bar, [o]) == []

    def test_calendar_closed_expires(self):
        eng = ExecutionEngine(ExecutionConfig(),
                              calendar_fn=lambda ts: False)
        o = eng.submit(instrument_id="X", side="buy",
                       quantity=D("1"), ts="t0")
        bar = self.Bar("t1", 10, 10, 10, 10)
        eng.process_bar(bar, [o])
        assert o.status is OrderStatus.EXPIRED
        assert o.reject_reason == "market closed"

    def test_bad_order_inputs(self):
        eng = self._engine()
        with pytest.raises(ExecutionError):
            eng.submit(instrument_id="X", side="hold",
                       quantity=D("1"), ts="t")
        with pytest.raises(ExecutionError):
            eng.submit(instrument_id="X", side="buy",
                       quantity=D("-1"), ts="t")
        with pytest.raises(ExecutionError, match="limit_price"):
            eng.submit(instrument_id="X", side="buy",
                       quantity=D("1"), ts="t",
                       order_type="limit")

    def test_stop_limit_requires_both_prices(self):
        eng = self._engine()
        with pytest.raises(ExecutionError, match="stop_price"):
            eng.submit(instrument_id="X", side="buy",
                       quantity=D("1"), ts="t",
                       order_type="stop_limit",
                       limit_price=D("10"))
