"""Group E — composable screening: AND/OR/NOT, explainable
pass/fail/unevaluable, evidence-based Shariah."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack  # noqa: E402

from omar_research import (  # noqa: E402
    Criterion,
    CriterionGroup,
    CriterionStatus,
    GroupMatch,
    Screen,
    ScreeningService,
    evaluate,
)


def test_composable_and_or_not_with_explanations():
    # ALL: revenue_growth > 0.10 AND debt_to_assets < 0.50
    screen = Screen(
        name="quality",
        root=CriterionGroup(match=GroupMatch.ALL, children=(
            Criterion(id="growth", field="revenue_growth",
                      op="gt", value=0.10,
                      label="growth > 10%"),
            Criterion(id="lev", field="debt_to_assets",
                      op="lt", value=0.50,
                      label="leverage < 50%"),
        )))
    svc = ScreeningService()
    ok = svc.evaluate(screen, {"revenue_growth": 0.15,
                               "debt_to_assets": 0.30},
                      subject_id="s1")
    assert ok.status is CriterionStatus.PASS
    assert ok.tree.children[0].observed == 0.15
    assert "satisfies" in ok.tree.children[0].reason

    fail = svc.evaluate(screen, {"revenue_growth": 0.05,
                                 "debt_to_assets": 0.30},
                        subject_id="s2")
    assert fail.status is CriterionStatus.FAIL
    assert "violates" in fail.tree.children[0].reason
    assert fail.tree.children[0].expected == 0.10

    # missing input → UNEVALUABLE (not fail, not pass)
    uneval = svc.evaluate(screen, {"revenue_growth": 0.15},
                          subject_id="s3")
    assert uneval.status is CriterionStatus.UNEVALUABLE
    assert "debt_to_assets" in uneval.missing_inputs
    assert "cannot evaluate" in uneval.tree.children[1].reason

    # ANY (OR): either signal suffices
    or_screen = Screen(
        name="either",
        root=CriterionGroup(match=GroupMatch.ANY, children=(
            Criterion(id="a", field="x", op="gt", value=10),
            Criterion(id="b", field="y", op="gt", value=10),
        )))
    either = svc.evaluate(or_screen, {"x": 5, "y": 99})
    assert either.status is CriterionStatus.PASS

    # NOT inverts pass↔fail, keeps unevaluable
    not_screen = Screen(
        name="neg", root=CriterionGroup(
            match=GroupMatch.NOT,
            children=(Criterion(id="c", field="flagged",
                                op="is_true", value=True),)))
    assert svc.evaluate(not_screen, {"flagged": True}).status \
        is CriterionStatus.FAIL
    assert svc.evaluate(not_screen, {"flagged": False}).status \
        is CriterionStatus.PASS
    assert svc.evaluate(not_screen, {}).status \
        is CriterionStatus.UNEVALUABLE

    # NOT requires exactly one child
    bad = Screen(name="bad", root=CriterionGroup(
        match=GroupMatch.NOT, children=(
            Criterion(id="1", field="x", op="eq", value=1),
            Criterion(id="2", field="y", op="eq", value=2))))
    with pytest.raises(ValueError):
        svc.evaluate(bad, {"x": 1, "y": 2})

    # nested trees work (AND of OR + NOT)
    nested = Screen(name="nested", root=CriterionGroup(
        match=GroupMatch.ALL, children=(
            CriterionGroup(match=GroupMatch.ANY, children=(
                Criterion(id="p", field="p", op="gte", value=1),
                Criterion(id="q", field="q", op="gte", value=1),
            )),
            CriterionGroup(match=GroupMatch.NOT, children=(
                Criterion(id="bad", field="watchlist",
                          op="is_true", value=True),)),
        )))
    r = svc.evaluate(nested, {"p": 0, "q": 1, "watchlist": False})
    assert r.status is CriterionStatus.PASS


def test_run_screen_counts_and_provider_failures():
    svc = ScreeningService()
    screen = Screen(name="m", root=Criterion(
        id="m", field="metric", op="gt", value=0))

    def provider(iid: str):
        if iid == "broken":
            raise RuntimeError("feed down")
        if iid == "uneval":
            return {}                      # input missing entirely
        return {"metric": 1 if iid == "good" else -1}

    out = svc.run(screen, ["good", "bad", "uneval", "broken"],
                  provider)
    assert out["counts"] == {"pass": 1, "fail": 1,
                             "unevaluable": 2}
    broken = next(r for r in out["results"]
                  if r["subject_id"] == "broken")
    assert any("provider:" in m for m in broken["missing_inputs"])
    assert "NOT counted as failures" in out["note"]


def test_shariah_is_evidence_based_never_assumed():
    svc = ScreeningService()

    # complete inputs, all within thresholds → PASS
    ok = svc.shariah("eq:1", inputs={
        "debt_to_assets": 0.20,
        "interest_income_ratio": 0.01,
        "non_permissible_revenue_ratio": 0.02,
        "liquid_assets_ratio": 0.10,
    })
    assert ok.status is CriterionStatus.PASS
    assert ok.tree.children[0].expected == 0.30   # threshold visible
    assert ok.tree.children[0].observed == 0.20

    # breach → FAIL with observed value in the reason
    bad = svc.shariah("eq:2", inputs={
        "debt_to_assets": 0.60,
        "interest_income_ratio": 0.01,
        "non_permissible_revenue_ratio": 0.02,
        "liquid_assets_ratio": 0.10,
    })
    assert bad.status is CriterionStatus.FAIL
    assert "0.6" in bad.tree.children[0].reason

    # missing ratios → UNEVALUABLE (never 'compliant')
    partial = svc.shariah("eq:3", inputs={"debt_to_assets": 0.10})
    assert partial.status is CriterionStatus.UNEVALUABLE
    assert "interest_income_ratio" in partial.missing_inputs
    assert partial.status is not CriterionStatus.PASS

    # no inputs at all → fully unevaluable
    none = svc.shariah("eq:4")
    assert none.status is CriterionStatus.UNEVALUABLE
    assert len(none.missing_inputs) == 4

    # claims-backed inputs (evidence integration)
    class FakeClaim:
        def __init__(self, cid, ratio, value):
            self.claim_id = cid
            self.extraction = {"ratio": ratio, "value": value}

    class FakeClaims:
        def list(self, *, subject=None, category=None):
            assert category == "shariah"
            return [
                FakeClaim("cl-1", "debt_to_assets", 0.25),
                FakeClaim("cl-2", "interest_income_ratio", 0.02),
                FakeClaim("cl-3", "non_permissible_revenue_ratio",
                          0.03),
                FakeClaim("cl-4", "liquid_assets_ratio", 0.15),
            ]

    with_claims = svc.shariah("eq:5", claims=FakeClaims())
    assert with_claims.status is CriterionStatus.PASS
    assert set(with_claims.evidence_refs) == {
        "cl-1", "cl-2", "cl-3", "cl-4"}

    # custom thresholds honored (operator's standard, documented)
    custom = svc.shariah("eq:6", inputs={"debt_to_assets": 0.40},
                         thresholds={"debt_to_assets": {
                             "max": 0.33, "rationale": "house rule"}})
    assert custom.status is CriterionStatus.FAIL
    assert custom.tree.children[0].expected == 0.33


def test_screening_persistence_and_module(tmp_path):
    engine, _ = make_stack(tmp_path,
                           ("data", "finance", "market", "research"))
    try:
        svc = engine.get_service("research.screening")
        assert isinstance(svc, ScreeningService)
        screen = Screen(name="quick", root=Criterion(
            id="q", field="v", op="gt", value=1))
        res = svc.evaluate(screen, {"v": 2}, subject_id="x")
        assert res.status is CriterionStatus.PASS
        comp = engine.health().component("module.research.engine")
        assert comp is not None and comp.status.value == "OK"
    finally:
        engine.stop()
