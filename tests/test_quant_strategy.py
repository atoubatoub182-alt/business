"""Phase 3 Group A/B tests — expression language, strategy specs,
validation, lifecycle, templates."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from omar_quant import (Action, BoundsError, ExpressionError,
                        Lifecycle, SIMULATION_MODE, StrategyRegistry,
                        StrategySpec, StrategyStateError,
                        StrategyValidationError, TEMPLATES,
                        ValidationReport, make_template,
                        materialise, parse, validate_spec)
from omar_quant.expressions import (evaluate, fields_used,
                                    required_features, ternary)
from omar_quant.store import QuantStore
from omar_quant.types import OrderIntent, ParamDef

D = Decimal

ROW = {
    "open": D("10"), "high": D("12"), "low": D("9"),
    "close": D("11"), "volume": D("1000"),
    "f_sma_close_5": D("10.5"),
    "f_rsi_close_14": D("65"),
}


class TestExpressionLanguage:
    def test_arithmetic_and_comparison(self):
        ast = parse("close * 2 + open > high")
        assert evaluate(ast, ROW) is True

    def test_boolean_ops(self):
        ast = parse("close > low and not (close < open)")
        assert ternary(ast, ROW) is True

    def test_three_valued_missing_propagates(self):
        ast = parse("f_sma_close_5 > close and close > low")
        # warm-up (field present, value None) → unevaluable, not False
        row = dict(ROW)
        row["f_sma_close_5"] = None
        assert ternary(ast, row) is None
        assert evaluate(ast, row) is None

    def test_decimal_precision(self):
        ast = parse("close / 4 == 2.75")
        assert evaluate(ast, ROW) is True

    def test_division_by_zero_raises(self):
        ast = parse("close / (close - close) > 1")
        with pytest.raises(ExpressionError, match="division by zero"):
            evaluate(ast, ROW)

    def test_unknown_function_rejected(self):
        with pytest.raises(ExpressionError, match="unknown function"):
            parse("mystery(close, 2)")
        with pytest.raises(ExpressionError, match="illegal character"):
            parse("__import__('os')")

    def test_illegal_characters_rejected(self):
        for bad in ("close ; drop", "close @ 1", "close [0]",
                    "close `x`", "1e999999__"):
            with pytest.raises(ExpressionError):
                parse(bad)

    def test_token_and_depth_bounds(self):
        with pytest.raises((BoundsError, ExpressionError)):
            parse(" and ".join(["close > 1"] * 60))
        deep = "(" * 40 + "close" + ")" * 40
        with pytest.raises((BoundsError, ExpressionError)):
            parse(deep)

    def test_trailing_garbage_rejected(self):
        with pytest.raises(ExpressionError, match="trailing"):
            parse("close > 1 close")

    def test_no_dynamic_code_in_source(self):
        src = (Path(__file__).parent.parent
               / "omar_quant" / "expressions.py").read_text()
        for banned in ("eval(", "exec(", "__import__",
                       "compile(", "globals()", "getattr("):
            assert banned not in src, banned

    def test_materialise_call_to_field(self):
        ast = parse("sma(close, 20) > close")
        m = materialise(ast)
        assert fields_used(m) == {"f_sma_close_20", "close"}
        assert required_features(parse("sma(close, 20) > close")) \
            == ("f_sma_close_20",)

    def test_materialise_rejects_non_literal_window(self):
        ast = parse("sma(close, close) > 1")
        with pytest.raises(ExpressionError,
                           match="positive integer literal"):
            materialise(ast)


def _spec(**over) -> StrategySpec:
    base = dict(
        strategy_id="t.strat", name="test", version="1.0",
        universe=("equity:XNAS:NVDA",),
        required_inputs=("open", "high", "low", "close", "volume"),
        entry_expr="sma(close, 20) > sma(close, 50)",
        exit_expr="sma(close, 20) < sma(close, 50)",
        sizing="fixed_allocation",
        sizing_params={"allocation_pct": "0.25"},
        portfolio_constraints={"max_position_pct": "0.5",
                               "max_positions": 3},
        execution_assumptions={"fill_model": "next_bar_open",
                               "slippage_bps": "5",
                               "fee_bps": "1"},
        params=(ParamDef(name="fast", type="int", default=20,
                         min=2, max=200),),
    )
    base.update(over)
    return StrategySpec(**base)


class TestStrategyValidation:
    def test_valid_spec_passes(self):
        r = validate_spec(_spec())
        assert r.ok, r.errors

    def test_bad_timeframe(self):
        r = validate_spec(_spec(timeframe="2d"))
        assert not r.ok and any("timeframe" in e for e in r.errors)

    def test_bad_sizing(self):
        r = validate_spec(_spec(sizing="yolo"))
        assert any("sizing" in e for e in r.errors)

    def test_unparseable_entry(self):
        r = validate_spec(_spec(entry_expr="close >"))
        assert any("entry_expr invalid" in e for e in r.errors)

    def test_non_boolean_entry(self):
        r = validate_spec(_spec(entry_expr="close + 1"))
        assert any("boolean condition" in e for e in r.errors)

    def test_missing_required_input(self):
        r = validate_spec(_spec(required_inputs=("close",),
                                 entry_expr="close > open"))
        assert any("open" in e for e in r.errors)

    def test_param_default_out_of_bounds(self):
        r = validate_spec(_spec(params=(
            ParamDef(name="fast", type="int", default=999,
                     min=2, max=200),)))
        assert any("outside" in e for e in r.errors)

    def test_universe_bound(self):
        uni = tuple(f"i{n}" for n in range(101))
        r = validate_spec(_spec(universe=uni))
        assert any("universe exceeds" in e for e in r.errors)

    def test_unknown_template(self):
        r = validate_spec(_spec(template="guaranteed_riches"))
        assert any("template" in e for e in r.errors)

    def test_same_bar_fill_warned(self):
        r = validate_spec(_spec(execution_assumptions={
            "fill_model": "same_bar_close"}))
        assert r.ok and any("optimistic bias" in w
                            for w in r.warnings)


class TestRegistryLifecycle:
    def _reg(self, tmp_path) -> StrategyRegistry:
        factory = _factory(tmp_path)
        store = QuantStore(factory, namespace="quant")
        store.ensure_schemas()
        return StrategyRegistry(store)

    def test_create_roundtrip(self, tmp_path):
        reg = self._reg(tmp_path)
        spec, report = reg.create(_spec())
        assert report.ok
        assert spec.state == "draft"
        got = reg.get("t.strat", "1.0")
        assert got is not None
        assert got.entry_expr == spec.entry_expr
        assert got.params[0].default == 20

    def test_duplicate_version_rejected(self, tmp_path):
        reg = self._reg(tmp_path)
        reg.create(_spec())
        with pytest.raises(StrategyValidationError,
                           match="already exists"):
            reg.create(_spec())

    def test_happy_path_transitions(self, tmp_path):
        reg = self._reg(tmp_path)
        reg.create(_spec())
        reg.validate("t.strat", "1.0")
        s = reg.transition("t.strat", "1.0", Lifecycle.VALIDATED)
        assert s.state == "validated"
        s = reg.transition("t.strat", "1.0", Lifecycle.ACTIVE)
        assert s.state == "active"
        s = reg.transition("t.strat", "1.0", Lifecycle.SUSPENDED)
        assert s.state == "suspended"
        s = reg.transition("t.strat", "1.0", Lifecycle.RETIRED)
        assert s.state == "retired"

    def test_illegal_transitions(self, tmp_path):
        reg = self._reg(tmp_path)
        reg.create(_spec())
        with pytest.raises(StrategyStateError):
            reg.transition("t.strat", "1.0", Lifecycle.ACTIVE)
        reg.transition("t.strat", "1.0", Lifecycle.VALIDATED)
        reg.transition("t.strat", "1.0", Lifecycle.ACTIVE)
        with pytest.raises(StrategyStateError):
            reg.transition("t.strat", "1.0", Lifecycle.VALIDATED)
        reg.transition("t.strat", "1.0", Lifecycle.RETIRED)
        with pytest.raises(StrategyStateError):
            reg.transition("t.strat", "1.0", Lifecycle.ACTIVE)

    def test_validate_fails_blocks_validated(self, tmp_path):
        reg = self._reg(tmp_path)
        bad = _spec(entry_expr="close >")
        reg.create(bad, validate=False)
        with pytest.raises(StrategyValidationError,
                           match="cannot validate"):
            reg.transition("t.strat", "1.0", Lifecycle.VALIDATED)


class TestTemplates:
    @pytest.mark.parametrize("t", sorted(TEMPLATES))
    def test_all_templates_build_and_validate(self, t):
        spec = make_template(t, strategy_id=f"tpl.{t}",
                             version="1",
                             universe=("equity:XNAS:NVDA",
                                       "equity:XNAS:AAPL"))
        r = validate_spec(spec)
        assert r.ok, (t, r.errors)
        assert "NOT a profitability claim" in spec.research_note

    def test_unknown_template_raises(self):
        with pytest.raises(StrategyValidationError):
            make_template("print_money", strategy_id="x",
                          version="1", universe=("a",))


class TestSimulationIdentity:
    def test_order_intent_requires_simulation_mode(self):
        intent = OrderIntent(instrument_id="equity:XNAS:NVDA",
                             side=__import__("omar_quant").Side.BUY,
                             quantity=Decimal("1"))
        assert intent.simulation_mode == SIMULATION_MODE
        with pytest.raises(ValueError, match="simulation-mode"):
            OrderIntent(instrument_id="x",
                        side=__import__("omar_quant").Side.BUY,
                        quantity=Decimal("1"),
                        simulation_mode="live")

    def test_signal_is_data(self):
        from omar_quant import Signal
        sig = Signal(strategy_id="s", instrument_id="i",
                     ts="2025-01-01T00:00:00+00:00",
                     action=Action.BUY, reason="test")
        assert sig.to_dict()["action"] == "buy"


def _factory(tmp_path):
    """Real RepositoryFactory over temp sqlite via data module."""
    from omar_data import DataInfrastructureModule
    from omar_core import CoreEngine

    cfg = {"modules": {"data.infrastructure": {
        "database": {"path": str(tmp_path / "q.sqlite3")},
        "storage": {"root": str(tmp_path / "storage")},
        "backup": {"dir": str(tmp_path / "backups")}}}}
    eng = CoreEngine(cfg)
    mod = DataInfrastructureModule()
    eng.register_module(mod)
    eng.start()
    # keep engine alive for the test duration
    _factory._engines = getattr(_factory, "_engines", [])
    _factory._engines.append(eng)
    return eng.get_service("data.repository")
