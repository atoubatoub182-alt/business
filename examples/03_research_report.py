#!/usr/bin/env python3
"""Offline example: end-to-end research workflow → 14-section
report rendered as markdown (no fabricated sections).

Run from the repo root:  python3 examples/03_research_report.py
"""

from __future__ import annotations

from _harness import ExampleStack, banner, bars

SECTION_TITLES = [
    "Executive Summary", "Methodology", "Instrument Overview",
    "Market Data & Quality", "Price History & Technicals",
    "Fundamental Analysis", "Valuation", "Macro Context",
    "News & Events", "Screening Results", "Shariah Review",
    "Risk Factors", "Evidence & Sources",
    "Limitations & Disclaimers",
]


def main() -> int:
    with ExampleStack("data", "evidence", "memory", "finance",
                      "market", "news", "analysis", "research") as eng:
        banner("prepare subject")
        fin = eng.get_service("finance.instruments")
        inst, _ = fin.register("NVDA", "equity", exchange="XNAS",
                               name="Nvidia Corporation",
                               country="US")
        mkt = eng.get_service("market.bars")
        mkt.ingest(inst.instrument_id, bars("NVDA", 40),
                   interval="1d", provider_id="p1")
        news = eng.get_service("news.intelligence")
        news.ingest([{"headline": "Nvidia beats estimates as AI "
                                 "chip demand surges",
                      "url": "https://wire.example/nvda-beats",
                      "guid": "ex-1"}], source_id="wire")

        banner("run full_research workflow")
        orch = eng.get_service("research.orchestrator")
        run = orch.run("full_research", inst.instrument_id)
        print(f"  run {run.run_id} status={run.status.value}")
        for step in run.steps:
            print(f"    - {step.step_id}: {step.status}"
                  + (f" ({step.output.get('reason', '')[:60]})"
                     if step.status == "unevaluable" else ""))

        banner("build the 14-section report")
        reports = eng.get_service("research.reports")
        rep = reports.build_from_run(
            inst.instrument_id,
            {s.step_id: s.output for s in run.steps},
            title="NVDA research (offline example)",
            run_id=run.run_id)
        print(f"  report {rep.report_id} "
              f"complete={rep.complete} "
              f"evidence_refs={list(rep.evidence_refs)}")
        assert rep.complete, "all 14 sections must be present"

        banner("rendered markdown (headings only)")
        md = rep.rendered_md
        headings = [ln for ln in md.splitlines()
                    if ln.startswith("## ")]
        for h in headings:
            print(f"  {h}")
        assert len(headings) == 14
        # absent inputs render as explicit unevaluable markers
        assert "unevaluable" in md.lower()
        # methodology declares offline status
        assert "UNVERIFIED offline" in md

        banner("persistence round-trip")
        got = reports.get(rep.report_id)
        assert got and got["complete"] is True
        print(f"  stored + rendered length = {len(md)} chars")

        # evidence claim attached (integration with omar_evidence)
        if rep.evidence_refs:
            claims = eng.get_service("claims.registry")
            claim = claims.try_get(rep.evidence_refs[0])
            print(f"  provenance claim: {claim.predicate} "
                  f"for {claim.subject}")

    banner("example complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
