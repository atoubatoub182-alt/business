"""Phase 3 Group C tests — backtest engine: chronological integrity,
no-look-ahead, determinism, corporate actions, audit trail, bounds."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase3_utils import make_qstack, sample_bars, service

from omar_backtest import BacktestConfig, BacktestError, BacktestEngine
from omar_quant import Lifecycle, make_template

D = Decimal

INSTR = "equity:XNAS:NVDA"
INSTR2 = "equity:XNAS:AAPL"


@pytest.fixture()
def stack(tmp_path):
    eng, mods = make_qstack(tmp_path, (
        "data", "finance", "market", "analysis", "quant",
        "backtest"))
    yield eng, mods
    eng.stop()


def _ingest(eng, iid, symbol, n, *, start_price=100.0,
            start_day=1, provider="p1"):
    service(eng, "market.bars").ingest(
        iid, sample_bars(symbol, n, start_price=start_price,
                         start_day=start_day),
        interval="1d", provider_id=provider)


def _strategy(eng, iid, template="trend_following", **params):
    reg = service(eng, "quant.strategies")
    spec = make_template(template, strategy_id=f"s.{iid[-4:]}",
                         version="1", universe=(iid,),
                         params=params)
    spec, report = reg.create(spec)
    assert report.ok, report.errors
    reg.transition(spec.strategy_id, "1", Lifecycle.VALIDATED)
    return reg.get(spec.strategy_id, "1")


def _cfg(iid, start="2025-01-15T00:00:00+00:00",
         end="2025-04-01T00:00:00+00:00", **over):
    base = dict(instruments=(iid,), interval="1d", start=start,
                end=end, initial_cash=D("100000"))
    base.update(over)
    return BacktestConfig(**base)


class TestEngineBasics:
    def test_single_instrument_run(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 90)
        spec = _strategy(eng, INSTR, fast=5, slow=20)
        bt = service(eng, "backtest.engine")
        res = bt.run(spec, _cfg(INSTR))
        assert res.status in ("ok", "unevaluable")
        assert res.equity_curve
        # equity points strictly within window
        assert all(_cfg(INSTR).start <= ts <= _cfg(INSTR).end
                   for ts, _ in res.equity_curve)
        # persisted
        got = bt.get_run(res.run_id)
        assert got is not None and got["run_id"] == res.run_id
        assert got["snapshot"]["content_hash"]

    def test_audit_chain_complete(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 90)
        spec = _strategy(eng, INSTR, fast=5, slow=20,
                         allocation_pct="0.5")
        bt = service(eng, "backtest.engine")
        res = bt.run(spec, _cfg(INSTR))
        stages = [a["stage"] for a in res.audit]
        assert stages[0] == "data"
        assert "feature" in stages
        assert stages[-1] == "performance"
        assert "execution" in stages or res.status == "unevaluable"
        # data stage carries snapshot provenance
        data = res.audit[0]
        assert data["snapshot_id"] and data["content_hash"]

    def test_deterministic_replay(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 90)
        spec = _strategy(eng, INSTR, fast=5, slow=20)
        bt = service(eng, "backtest.engine")
        r1 = bt.run(spec, _cfg(INSTR))
        r2 = bt.run(spec, _cfg(INSTR))
        assert r1.equity_curve == r2.equity_curve
        assert r1.trades == r2.trades
        assert r1.run_id != r2.run_id  # distinct records

    def test_invalid_strategy_rejected(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 60)
        from omar_quant import StrategySpec
        bad = StrategySpec(strategy_id="bad", name="bad",
                           version="1",
                           universe=(INSTR,),
                           entry_expr="close >", exit_expr="close < 1")
        bt = service(eng, "backtest.engine")
        with pytest.raises(BacktestError, match="invalid"):
            bt.run(bad, _cfg(INSTR))

    def test_empty_window_rejected(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 10)
        spec = _strategy(eng, INSTR)
        bt = service(eng, "backtest.engine")
        with pytest.raises(BacktestError,
                           match="no observations|snapshot"):
            bt.run(spec, _cfg(INSTR, start="2030-01-01T00:00:00+00:00",
                             end="2030-06-01T00:00:00+00:00"))

    def test_max_bars_bound(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 90)
        spec = _strategy(eng, INSTR)
        bt = service(eng, "backtest.engine")
        with pytest.raises(BacktestError):
            bt.run(spec, _cfg(INSTR, max_bars=5))

    def test_single_mode_requires_one_instrument(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 60)
        spec = _strategy(eng, INSTR)
        bt = service(eng, "backtest.engine")
        with pytest.raises(BacktestError, match="exactly one"):
            bt.run(spec, _cfg(INSTR, mode="single",
                             instruments=(INSTR, INSTR2)))


class TestTemporalIntegrity:
    def test_future_data_does_not_change_history(self, stack):
        """Appending bars AFTER the window must not alter the run."""
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 80)   # through ~2025-03-21
        spec = _strategy(eng, INSTR, fast=5, slow=20)
        bt = service(eng, "backtest.engine")
        cfg = _cfg(INSTR, start="2025-01-20T00:00:00+00:00",
                   end="2025-03-01T00:00:00+00:00")
        r1 = bt.run(spec, cfg)
        # new future observations appear (beyond end)
        _ingest(eng, INSTR, "NVDA", 140)
        r2 = bt.run(spec, cfg)
        assert r1.equity_curve == r2.equity_curve
        assert r1.trades == r2.trades

    def test_unevaluable_during_warmup_not_traded(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 90)
        spec = _strategy(eng, INSTR, fast=5, slow=20)
        bt = service(eng, "backtest.engine")
        res = bt.run(spec, _cfg(INSTR))
        assert res.unevaluable_decisions >= 1
        # no trade before warm-up completes (first decision window)
        if res.trades:
            first_trade_ts = min(t["ts"] for t in res.trades)
            warmup_end = _cfg(INSTR).start
            assert first_trade_ts > warmup_end

    def test_no_lookahead_mutation_probe(self, stack):
        """Changing an already-processed bar's FUTURE neighbour
        cannot change signals generated at earlier timestamps."""
        eng, _ = stack
        bars_svc = service(eng, "market.bars")
        _ingest(eng, INSTR, "NVDA", 90)
        spec = _strategy(eng, INSTR, fast=5, slow=20)
        bt = service(eng, "backtest.engine")
        cfg = _cfg(INSTR, start="2025-01-20T00:00:00+00:00",
                   end="2025-03-10T00:00:00+00:00")
        r1 = bt.run(spec, cfg)
        # corrupt a bar AFTER the window end
        after = bars_svc.get_range(
            INSTR, interval="1d",
            start="2025-03-11T00:00:00+00:00", limit=5)
        if after:
            bars_svc.correct_bar(after[0].bar_id, close=999.0,
                                 reason="future probe")
            r2 = bt.run(spec, cfg)
            assert r1.equity_curve == r2.equity_curve


class TestMultiInstrument:
    def test_portfolio_run_two_instruments(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 90, start_price=100.0)
        _ingest(eng, INSTR2, "AAPL", 90, start_price=500.0)
        iid_pair = (INSTR, INSTR2)
        reg = service(eng, "quant.strategies")
        spec = make_template(
            "trend_following", strategy_id="s.multi", version="1",
            universe=iid_pair,
            params={"fast": 5, "slow": 20,
                    "allocation_pct": "0.4",
                    "max_position_pct": "0.5"})
        spec, report = reg.create(spec)
        assert report.ok, report.errors
        reg.transition("s.multi", "1", Lifecycle.VALIDATED)
        spec = reg.get("s.multi", "1")
        bt = service(eng, "backtest.engine")
        res = bt.run(spec, _cfg(INSTR, instruments=iid_pair))
        assert res.status in ("ok", "unevaluable")
        # weights respect max_position_pct when positions exist
        for w in res.final_portfolio.get("weights", {}).values():
            assert float(w) <= 0.51

    def test_end_liquidation(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 90)
        spec = _strategy(eng, INSTR, fast=5, slow=20)
        bt = service(eng, "backtest.engine")
        res = bt.run(spec, _cfg(INSTR, liquidate_at_end=True))
        # either no trades or everything flattened
        assert res.final_portfolio["positions"] == {} or \
            not res.trades
        assert any("end liquidation" in w for w in res.warnings) \
            or not res.trades


class TestCorporateActions:
    def test_dividend_credited_as_cash(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 90)
        actions = service(eng, "market.actions")
        actions.record(INSTR, "dividend", "2025-02-15T00:00:00+00:00",
                       amount=1.5, currency="USD",
                       description="test dividend")
        # hold a position across the ex-date via a constant series:
        # entry always true → buy once, never exits
        reg = service(eng, "quant.strategies")
        from omar_quant import StrategySpec
        spec = StrategySpec(
            strategy_id="s.div", name="hold", version="1",
            universe=(INSTR,),
            required_inputs=("open", "high", "low", "close",
                             "volume"),
            entry_expr="close > 0", exit_expr="close < 0",
            sizing="fixed_allocation",
            sizing_params={"allocation_pct": "0.9"},
            execution_assumptions={"fill_model": "next_bar_open"})
        spec, rep = reg.create(spec)
        assert rep.ok, rep.errors
        reg.transition("s.div", "1", Lifecycle.VALIDATED)
        spec = reg.get("s.div", "1")
        bt = service(eng, "backtest.engine")
        res = bt.run(spec, _cfg(INSTR))
        divs = [a for a in res.audit
                if a["stage"] == "corporate_action"
                and a.get("type") == "dividend"]
        assert divs, "dividend event must appear in the audit"
        assert float(divs[0]["cash_delta"]) > 0

    def test_split_uses_adjusted_price_scale(self, stack):
        eng, _ = stack
        _ingest(eng, INSTR, "NVDA", 90)
        actions = service(eng, "market.actions")
        actions.record(INSTR, "split", "2025-02-15T00:00:00+00:00",
                       ratio=2.0, description="2:1")
        reg = service(eng, "quant.strategies")
        from omar_quant import StrategySpec
        spec = StrategySpec(
            strategy_id="s.split", name="hold", version="1",
            universe=(INSTR,),
            required_inputs=("open", "high", "low", "close",
                             "volume"),
            entry_expr="close > 0", exit_expr="close < 0",
            sizing="fixed_allocation",
            sizing_params={"allocation_pct": "0.5"})
        spec, rep = reg.create(spec)
        assert rep.ok
        reg.transition("s.split", "1", Lifecycle.VALIDATED)
        spec = reg.get("s.split", "1")
        bt = service(eng, "backtest.engine")
        res = bt.run(spec, _cfg(INSTR))
        # adjusted scale: audit records split handling; equity
        # remains finite and continuous (no crash, no nan)
        evs = [a for a in res.audit
               if a["stage"] == "corporate_action"]
        assert evs and evs[0]["type"] == "split"
        assert "split back-adjusted" in evs[0]["handling"]
        vals = [float(v) for _, v in res.equity_curve]
        assert all(v == v and v > 0 for v in vals)
