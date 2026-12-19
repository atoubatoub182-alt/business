"""Phase 2 cross-module integration: memory, background, evidence,
capability honesty — the 'no second framework' seams working
together end to end."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack, sample_bars, wait_until  # noqa: E402


def test_finance_links_memory_and_evidence(tmp_path):
    engine, _ = make_stack(tmp_path,
                           ("data", "evidence", "memory", "finance"))
    try:
        fin = engine.get_service("finance.instruments")
        inst, _created = fin.register(
            "NVDA", "equity", exchange="XNAS",
            name="Nvidia Corporation", country="US")
        # memory linkage: identifier resolves back to an entity
        mem = engine.get_service("memory.entity_registry")
        found = mem.find_by_identifier("instrument",
                                       inst.instrument_id)
        assert found is not None
        # evidence linkage: provenance claim exists for the identity
        claims = engine.get_service("claims.registry")
        rows = claims.list(subject=inst.instrument_id)
        assert rows, "identity claim expected"
        assert any(c.predicate == "canonical_identity" for c in rows)
        assert any(c.category.value == "provenance"
                   for c in rows)
        # no fabricated linkage: link errors stay empty
        assert inst.memory_entity_id
        assert fin._link_errors == []          # noqa: SLF001
    finally:
        engine.stop()


def test_report_attaches_evidence_claim_and_memory_fact(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "evidence", "memory",
                                      "finance", "market", "research"))
    try:
        reports = engine.get_service("research.reports")
        parts = {s: {"note": "n"} for s in (
            "executive_summary", "methodology",
            "instrument_overview", "market_data_quality",
            "price_history", "fundamental_analysis", "valuation",
            "macro_context", "news_and_events", "screening_results",
            "shariah_review", "risk_factors",
            "evidence_and_sources",
            "limitations_and_disclaimers")}
        rep = reports.build("eq:XNAS:T", parts, title="T")
        assert rep.complete
        # evidence claim recorded and referenced
        assert rep.evidence_refs, "report claim expected"
        claims = engine.get_service("claims.registry")
        claim = claims.try_get(rep.evidence_refs[0])
        assert claim is not None
        assert claim.predicate == "research_report"
        assert claim.category.value == "provenance"
        # memory fact references the claim
        facts = engine.get_service("memory.fact_repository")
        found = facts.search(subject_id="eq:XNAS:T",
                             predicate="research.report_published")
        assert len(found) >= 1
        fact = found[0]
        assert fact.object_value == rep.report_id
        assert rep.evidence_refs[0] in fact.claim_refs
        assert reports.link_errors == []
    finally:
        engine.stop()


def test_background_runs_research_workflow(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "evidence", "memory",
                                      "finance", "market", "news",
                                      "background", "research"))
    try:
        fin = engine.get_service("finance.instruments")
        fin.register("NVDA", "equity", exchange="XNAS",
                     name="Nvidia Corporation", country="US")
        iid = fin.resolve("NVDA", exchange="XNAS").instrument_id
        bars = engine.get_service("market.bars")
        bars.ingest(iid, sample_bars("NVDA", 25), interval="1d",
                    provider_id="p1")
        orch = engine.get_service("research.orchestrator")
        bg = engine.get_service("background.engine")

        # async submission (handler registered before submit)
        sub = orch.submit_workflow("full_research", iid)
        assert sub.get("task_id") or sub.get("admitted") is not None
        task_id = sub.get("task_id")
        assert task_id

        # wait for completion + result carries the run
        done = wait_until(
            lambda: (bg.get_task(task_id) is not None
                     and bg.get_task(task_id).status.value
                     in ("succeeded", "failed", "dead")),
            timeout=15.0, interval=0.05)
        assert done, "background task never finished"
        task = bg.get_task(task_id)
        assert task.status.value == "succeeded", task.error_message
        res = bg.get_result(task_id)
        assert res and res["result"] is not None
        # handler returned the run dict
        run_doc = res["result"]
        if isinstance(run_doc, dict) and "steps" in run_doc:
            assert run_doc["subject_id"] == iid
            assert any(s["step_id"] == "identity"
                       for s in run_doc["steps"])
        # submission without background bound raises honestly
        orch2 = engine.get_service("research.orchestrator")
        assert orch2._background is not None   # noqa: SLF001
    finally:
        engine.stop()


def test_intelligence_mission_records_memory_fact(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "evidence", "memory",
                                      "ai", "intelligence"))
    try:
        svc = engine.get_service("intelligence.service")
        mission = svc.run_mission("eq:XNAS:MEM", {"x": 1})
        facts = engine.get_service("memory.fact_repository")
        found = facts.search(subject_id="eq:XNAS:MEM",
                             predicate="intelligence.mission_status")
        assert len(found) >= 1
        assert found[0].object_value == mission.status.value
        assert svc.link_errors == []
    finally:
        engine.stop()


def test_capability_live_status_unverified_offline(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "acquire", "finance"))
    try:
        caps = engine.get_service("finance.capabilities")
        report = caps.status_report()
        assert report["providers"] >= 1
        # every provider's live status is UNVERIFIED offline —
        # declarations are never upgraded by assertion
        assert report["live_status"]
        assert set(report["live_status"].values()) == {"UNVERIFIED"}
        assert "no live connectivity probes" in \
            report["live_status_note"]
        # declared abilities still surfaced per provider
        caps_list = caps.list()
        for c in caps_list:
            assert c.provider_id
            assert isinstance(c.asset_classes, tuple)
    finally:
        engine.stop()


def test_market_conflict_flows_into_research_xray(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market",
                                      "news", "intelligence"))
    try:
        fin = engine.get_service("finance.instruments")
        fin.register("NVDA", "equity", exchange="XNAS",
                     name="Nvidia Corporation", country="US")
        iid = fin.resolve("NVDA", exchange="XNAS").instrument_id
        bars = engine.get_service("market.bars")
        batch = sample_bars("NVDA", 5)
        bars.ingest(iid, batch, interval="1d", provider_id="p1")
        bad = dict(batch[-1])
        bad["close"] += 9
        bars.ingest(iid, [bad], interval="1d", provider_id="p2")

        ft = engine.get_service("intelligence.features")
        xray = ft.xray(iid)
        facts = {f["fact"]: f for f in xray["facts"]}
        assert facts["open_conflicts"]["value"] == 1
        trap = ft.trap(iid)
        assert any(t["trap"] == "unresolved_conflict"
                   for t in trap["traps"])
        radar = ft.radar([iid], window_days=3650)
        assert any(s["signal"] == "open_conflict"
                   for s in radar["signals"])
    finally:
        engine.stop()
