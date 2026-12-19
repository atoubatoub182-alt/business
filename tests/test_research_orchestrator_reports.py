"""Group E — orchestration (failure transparency) + 14-section
reports + research objects."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack, sample_bars  # noqa: E402

from omar_research import (  # noqa: E402
    REQUIRED_IDS,
    ReportError,
    SECTION_SPECS,
    ResearchOrchestrator,
    RunStatus,
    StepSpec,
)


def research_services(engine):
    return (engine.get_service("research.orchestrator"),
            engine.get_service("research.reports"),
            engine.get_service("research.objects"))


# ---------------------------------------------------------------- reports
def test_report_has_exactly_14_required_sections():
    assert len(SECTION_SPECS) == 14
    assert len(REQUIRED_IDS) == 14
    ids = [s.id for s in SECTION_SPECS]
    assert len(ids) == len(set(ids))
    # documented ids (docs must match implementation)
    assert ids == [
        "executive_summary", "methodology", "instrument_overview",
        "market_data_quality", "price_history",
        "fundamental_analysis", "valuation", "macro_context",
        "news_and_events", "screening_results", "shariah_review",
        "risk_factors", "evidence_and_sources",
        "limitations_and_disclaimers",
    ]


def test_report_build_validates_and_renders(tmp_path):
    engine, _ = make_stack(tmp_path,
                           ("data", "finance", "market", "research"))
    try:
        _orch, reports, _objs = research_services(engine)
        parts = {s.id: {"note": "content"} for s in SECTION_SPECS}
        # missing required → refuse (no silent gaps)
        with pytest.raises(ReportError) as ei:
            reports.build("eq:XNAS:T", {k: v for k, v in parts.items()
                                        if k != "valuation"})
        assert "valuation" in str(ei.value)
        # allow_missing → incomplete report, rendered note present
        partial = reports.build(
            "eq:XNAS:T", {k: v for k, v in parts.items()
                          if k != "valuation"},
            allow_missing=True)
        assert not partial.complete
        assert partial.missing_required == ("valuation",)
        assert "**UNEVALUABLE**" in partial.rendered_md
        assert "## Valuation" in partial.rendered_md
        # complete build
        full = reports.build("eq:XNAS:T", parts, title="T report")
        assert full.complete
        assert full.rendered_md.startswith("# T report")
        # roundtrip
        got = reports.get(full.report_id)
        assert got and got["complete"] is True
        assert reports.get_rendered(full.report_id) == full.rendered_md
        listed = reports.list(subject_id="eq:XNAS:T")
        assert len(listed) == 2
    finally:
        engine.stop()


def test_build_from_run_produces_complete_honest_report(tmp_path):
    engine, _ = make_stack(tmp_path,
                           ("data", "finance", "market", "research"))
    try:
        _orch, reports, _objs = research_services(engine)
        steps = {
            "identity": {"symbol": "NVDA", "name": "Nvidia"},
            "price_history": {"close_count": 10, "last_close": 100},
            "valuation_inputs": {
                "reason": "no valuation assumptions supplied"},
        }
        rep = reports.build_from_run("eq:XNAS:NVDA", steps,
                                     title="NVDA research")
        assert rep.complete            # all 14 filled (honestly)
        md = rep.rendered_md
        assert "## Executive Summary" in md
        assert "## Shariah Review" in md
        assert "unevaluable" in md.lower()   # absent parts labeled
        # methodology declares offline status
        assert "UNVERIFIED offline" in md
        # no fabricated valuation number
        assert "intrinsic_value_per_share" not in md
    finally:
        engine.stop()


# ------------------------------------------------------------ orchestrator
def test_orchestrator_failure_semantics(tmp_path):
    engine, _ = make_stack(tmp_path,
                           ("data", "finance", "market", "research"))
    try:
        orch, _rep, _obj = research_services(engine)

        def ok_step(state):
            return {"value": 1}

        def fail_step(state):
            raise RuntimeError("boom")

        def optional_fail(state):
            raise ValueError("soft failure")

        def uneval_step(state):
            return {"_status": "unevaluable",
                    "reason": "input not available"}

        orch.register_workflow("w_required_fail", (
            StepSpec("a", ok_step),
            StepSpec("b", fail_step, required=True),
            StepSpec("c", ok_step, required=True),
        ))
        run = orch.run("w_required_fail", "subj:1")
        assert run.status is RunStatus.FAILED
        assert [s.step_id for s in run.steps] == ["a", "b"]
        assert "boom" in run.steps[1].error
        assert orch.get_run(run.run_id)["status"] == "failed"

        orch.register_workflow("w_optional_fail", (
            StepSpec("a", ok_step),
            StepSpec("b", optional_fail, required=False),
            StepSpec("c", ok_step, required=True),
        ))
        run2 = orch.run("w_optional_fail", "subj:1")
        assert run2.status is RunStatus.DEGRADED
        assert [s.status for s in run2.steps] == [
            "ok", "failed", "ok"]
        assert "soft failure" in run2.steps[1].error

        orch.register_workflow("w_uneval", (
            StepSpec("a", uneval_step, required=True),
        ))
        run3 = orch.run("w_uneval", "subj:1")
        assert run3.status is RunStatus.DEGRADED   # honest signal
        assert run3.steps[0].status == "unevaluable"
        assert "not available" in run3.steps[0].output["reason"]

        # validation
        with pytest.raises(ValueError):
            orch.register_workflow("empty", ())
        with pytest.raises(KeyError):
            orch.run("nope", "s")
        dupes = (StepSpec("x", ok_step), StepSpec("x", ok_step))
        with pytest.raises(ValueError):
            orch.register_workflow("dup", dupes)
    finally:
        engine.stop()


def test_full_research_workflow_end_to_end(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market",
                                      "news", "analysis", "research"))
    try:
        orch, reports, _obj = research_services(engine)
        # prepare subject: instrument + bars + one news item
        fin = engine.get_service("finance.instruments")
        fin.register("NVDA", "equity", exchange="XNAS",
                     name="Nvidia Corporation", country="US")
        iid = fin.resolve("NVDA", exchange="XNAS").instrument_id
        bars = engine.get_service("market.bars")
        batch = sample_bars("NVDA", 40)
        bars.ingest(iid, batch, interval="1d", provider_id="p1")
        news = engine.get_service("news.intelligence")
        news.ingest([{"headline": "Nvidia beats estimates, shares "
                                 "surge on AI demand",
                      "url": "https://w.com/nvda", "guid": "n1"}],
                    source_id="wire1")

        run = orch.run("full_research", iid)
        step_ids = [s.step_id for s in run.steps]
        assert step_ids[0] == "identity"
        by_id = {s.step_id: s for s in run.steps}
        assert by_id["identity"].status == "ok"
        assert by_id["identity"].output["symbol"] == "NVDA"
        assert by_id["price_history"].status == "ok"
        assert by_id["price_history"].output["close_count"] == 40
        # no assumptions → valuation honestly unevaluable
        assert by_id["valuation_inputs"].status == "unevaluable"
        assert "never fabricated" in \
            by_id["valuation_inputs"].output["reason"]
        # run degraded (unevaluable recorded) but persisted
        assert run.status in (RunStatus.DEGRADED, RunStatus.OK)
        assert orch.get_run(run.run_id) is not None

        # report assembled from the run covers all 14 sections
        rep = reports.build_from_run(
            iid, {s.step_id: s.output for s in run.steps},
            title="NVDA full research", run_id=run.run_id)
        assert rep.complete
        assert rep.run_id == run.run_id
        # screening step produced unevaluable shariah (no inputs)
        scr = next(s for s in run.steps
                   if s.step_id == "screening_inputs")
        assert scr.status in ("unevaluable", "ok")
        shariah = scr.output.get("shariah", {})
        if shariah:
            assert shariah["status"] in ("unevaluable", "pass",
                                         "fail")
    finally:
        engine.stop()


# --------------------------------------------------------- research objects
def test_research_objects_notes_theses_evidence(tmp_path):
    engine, _ = make_stack(tmp_path,
                           ("data", "finance", "market", "research"))
    try:
        _orch, _rep, objs = research_services(engine)
        note = objs.create_note("eq:XNAS:NVDA", "Channel checks",
                                "Lead times stable at 12 weeks",
                                tags=["supply"],
                                evidence_refs=["cl-100"])
        assert note["kind"] == "note" and note["status"] == "draft"
        assert note["evidence_refs"] == ["cl-100"]

        thesis = objs.create_thesis(
            "eq:XNAS:NVDA",
            "AI capex cycle extends through 2027",
            rationale="hyperscaler capex guidance rising",
            evidence_refs=["cl-100", "cl-200"])
        assert thesis["kind"] == "thesis"
        assert thesis["title"].startswith("AI capex")

        # evidence linking appends, never replaces silently
        updated = objs.link_evidence(thesis["object_id"], ["cl-300"])
        assert updated["evidence_refs"] == [
            "cl-100", "cl-200", "cl-300"]

        # status transitions validated
        st = objs.update(thesis["object_id"], status="active")
        assert st["status"] == "active"
        with pytest.raises(ValueError):
            objs.update(thesis["object_id"], status="banana")
        with pytest.raises(KeyError):
            objs.update("ro-nope", title="x")
        with pytest.raises(ValueError):
            objs.create_note("", "", "")

        notes = objs.list(subject_id="eq:XNAS:NVDA")
        assert len(notes) == 2
        only_thesis = objs.list(subject_id="eq:XNAS:NVDA",
                                kind="thesis")
        assert len(only_thesis) == 1
    finally:
        engine.stop()
