"""Group C — valuation models + macro relationship classes."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack  # noqa: E402

from omar_analysis import (  # noqa: E402
    AnalysisModule,
    InsufficientDataError,
    MacroService,
    RelationshipClass,
    ValuationError,
    ValuationService,
    relationship_class,
)

D = Decimal

BASE_DCF = {
    "wacc": "0.10", "fcf0": "100", "growth": "0.05", "years": 3,
    "terminal": {"method": "gordon", "growth": "0.02"},
    "net_debt": "200", "shares": "100", "price": "10",
}


# ------------------------------------------------------------------- dcf
def test_dcf_matches_hand_computation():
    svc = ValuationService()
    res = svc.dcf("valuation:test:1", BASE_DCF)
    # hand math: pv(105/1.1 + 110.25/1.21 + 115.7625/1.331)
    pv = (D("105") / D("1.1") + D("110.25") / D("1.21")
          + D("115.7625") / D("1.331"))
    tv = D("115.7625") * D("1.02") / (D("0.10") - D("0.02"))
    pv_tv = tv / D("1.331")
    ev = pv + pv_tv
    eq = ev - D("200")
    per = eq / D("100")
    assert abs(D(res["enterprise_value"]) - ev) < D("0.001")
    assert abs(D(res["intrinsic_value_per_share"]) - per) < D("0.001")
    # assumptions echoed — nothing hidden
    assert res["assumptions"]["wacc"] == "0.10"
    assert res["terminal_method"] == "gordon"
    assert len(res["pv_schedule"]) == 3
    # margin of safety present (price 10 < intrinsic ~11.82)
    assert D(res["margin_of_safety"]) > 0


def test_dcf_validation_and_warnings():
    svc = ValuationService()
    bad = dict(BASE_DCF)
    bad["wacc"] = "0.01"
    bad["terminal"] = {"method": "gordon", "growth": "0.02"}
    with pytest.raises(ValuationError):
        svc.dcf("v", bad)                        # g >= wacc
    bad2 = dict(BASE_DCF)
    bad2["shares"] = "0"
    with pytest.raises(ValuationError):
        svc.dcf("v", bad2)
    bad3 = dict(BASE_DCF)
    bad3["terminal"] = {"method": "magic"}
    with pytest.raises(ValuationError):
        svc.dcf("v", bad3)
    bad4 = dict(BASE_DCF)
    bad4["fcfs"] = ["100"]                       # wrong length
    with pytest.raises(ValuationError):
        svc.dcf("v", bad4)
    # explicit fcfs path (no hidden growth model)
    res = svc.dcf("v", {**{k: v for k, v in BASE_DCF.items()
                           if k != "fcf0" and k != "growth"},
                        "fcfs": ["110", "120", "130"], "years": 3})
    assert D(res["pv_explicit"]) > 0


def test_scenarios_and_sensitivity():
    svc = ValuationService()
    cases = {
        "bear": {**BASE_DCF, "wacc": "0.12", "growth": "0.02"},
        "base": BASE_DCF,
        "bull": {**BASE_DCF, "wacc": "0.08", "growth": "0.07"},
    }
    sc = svc.scenarios("v", cases, price="10")
    assert set(sc["scenarios"]) == {"bear", "base", "bull"}
    assert D(sc["min_per_share"]) <= D(sc["max_per_share"])
    assert isinstance(sc["price_in_range"], bool)

    sens = svc.sensitivity(
        BASE_DCF,
        wacc_values=["0.08", "0.10", "0.12"],
        terminal_growth_values=["0.01", "0.02"])
    assert len(sens["rows"]) == 2
    row = sens["rows"][0]
    assert "wacc_0.08" in row and "wacc_0.12" in row
    # higher wacc → lower value (gordon, same growth)
    assert D(row["wacc_0.08"]) > D(row["wacc_0.12"])
    # invalid cell raises, never clipped silently
    with pytest.raises(ValuationError):
        svc.sensitivity(BASE_DCF, wacc_values=["0.02"],
                        terminal_growth_values=["0.05"])


def test_relative_and_dividend_models():
    svc = ValuationService()
    rel = svc.relative("v", metric_value="5", metric="eps", peers=[
        {"name": "peer1", "multiple": "18"},
        {"name": "peer2", "multiple": "22"},
        {"name": "peer3", "multiple": "20"},
    ])
    assert rel["mean_multiple"] == "20.0000"
    assert rel["implied_median"] == "100.0000"    # 5 × 20
    assert rel["warnings"]                        # caveats visible

    div = svc.dividend("v", dps="2", required_return="0.09",
                       growth="0.03")
    assert D(div["value_per_share"]) == (D("2") / D("0.06")).quantize(
        D("0.0001"))
    with pytest.raises(ValuationError):
        svc.dividend("v", dps="2", required_return="0.03",
                     growth="0.03")               # r <= g undefined
    with pytest.raises(ValuationError):
        svc.dividend("v", dps="2", required_return="0.02",
                     growth="0.03")


# ------------------------------------------------------------------ macro
def test_macro_relationship_classes_are_kept_apart():
    m = MacroService()
    obs = m.observe("cpi", [1, 2, 3, 4], "rates", [2, 3, 4, 5])
    assert relationship_class(obs) is RelationshipClass.OBSERVED
    assert obs["n"] == 4 and "no relationship" in obs["claim"]

    th = m.theoretical("higher rates slow lending",
                       mechanism="cost of credit channel",
                       direction="negative")
    assert relationship_class(th) is RelationshipClass.THEORETICAL
    assert "NOT an observation" in th["claim"]

    hyp = m.hypothesis("rate cuts lift housing starts",
                       test_plan="event study around 8 cuts",
                       observable="housing starts y/y",
                       falsifier="no lift within 2 quarters")
    assert relationship_class(hyp) is RelationshipClass.HYPOTHESIS
    assert hyp["status"] == "untested"

    with pytest.raises(ValueError):
        m.theoretical("", mechanism="x")
    with pytest.raises(ValueError):
        m.hypothesis("s", test_plan="", observable="o", falsifier="f")


def test_macro_statistical_requires_enough_data():
    m = MacroService()
    xs = list(range(10))
    ys = [2 * x for x in xs]                      # perfect positive
    st = m.correlate("x", xs, "y", ys)
    assert relationship_class(st) is RelationshipClass.STATISTICAL
    assert D(st["r"]) == D("1.0000")
    assert "not causation" in st["claim"]
    # too few points → refuses to compute
    with pytest.raises(InsufficientDataError):
        m.correlate("x", [1, 2, 3], "y", [2, 4, 6])
    # zero variance → undefined, not 0
    with pytest.raises(InsufficientDataError):
        m.correlate("x", [5] * 10, "y", list(range(10)))
    # mismatched lengths
    with pytest.raises(InsufficientDataError):
        m.observe("a", [1, 2], "b", [1])
    # negative correlation detected
    st2 = m.correlate("x", xs, "y", [-2 * x for x in xs])
    assert D(st2["r"]) == D("-1.0000")


# ----------------------------------------------------------- store/module
def test_analysis_store_roundtrip_and_module(tmp_path):
    engine, _ = make_stack(tmp_path,
                           ("data", "finance", "market", "analysis"))
    try:
        assert engine.get_service("analysis.fundamentals") is not None
        assert engine.get_service("analysis.technical") is not None
        assert engine.get_service("analysis.valuation") is not None
        assert engine.get_service("analysis.macro") is not None
        comp = engine.health().component("module.analysis.engine")
        assert comp is not None and comp.status.value == "OK"

        # persistence through the store (registered service)
        store = engine.get_service("analysis.store")
        store.insert_valuation({
            "id": "val-1", "instrument_id": "equity:XNAS:PERSIST",
            "kind": "dcf",
            "report_json": '{"intrinsic_value_per_share": "11.8246"}',
            "computed_at": "2026-03-04T00:00:00+00:00",
            "created_at": "2026-03-04T00:00:00+00:00",
            "updated_at": "2026-03-04T00:00:00+00:00",
        })
        rows = store.list_valuations(instrument_id="equity:XNAS:PERSIST")
        assert len(rows) == 1
        assert rows[0]["kind"] == "dcf"

        # end-to-end: fundamentals via service + market bars for techs
        fund = engine.get_service("analysis.fundamentals")
        rep = fund.compute("equity:XNAS:PERSIST",
                           {"revenue": "10", "net_income": "2"})
        assert rep.value("net_margin") == D("0.2")
    finally:
        engine.stop()
