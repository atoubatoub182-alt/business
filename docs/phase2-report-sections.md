# Phase 2 Report Sections (14 required)

The report generation backend (`omar_research.reports`) assembles
exactly these 14 sections. Ids are stable and asserted by
`tests/test_phase2_docs_match.py` against `SECTION_SPECS`.

| # | Section id | Title | Notes |
|---|-----------|-------|-------|
| 1 | `executive_summary` | Executive Summary | bottom line, verdict, key numbers |
| 2 | `methodology` | Methodology | sources, models, assumptions, offline status |
| 3 | `instrument_overview` | Instrument Overview | canonical identity, exchange, asset class |
| 4 | `market_data_quality` | Market Data & Quality | availability, quality scores, conflicts |
| 5 | `price_history` | Price History & Technicals | recent prices, indicators, warm-up notes |
| 6 | `fundamental_analysis` | Fundamental Analysis | explicit-formula metrics and unevaluable ones |
| 7 | `valuation` | Valuation | DCF/relative/dividend with assumptions echoed |
| 8 | `macro_context` | Macro Context | classified macro relationships |
| 9 | `news_and_events` | News & Events | clusters, event classes, confirmed vs rumor |
| 10 | `screening_results` | Screening Results | pass/fail/unevaluable with explanations |
| 11 | `shariah_review` | Shariah Review | evidence-based screen or explicit unevaluable |
| 12 | `risk_factors` | Risk Factors | risks observed in the data, not advice |
| 13 | `evidence_and_sources` | Evidence & Sources | claims, provenance, provider attributions |
| 14 | `limitations_and_disclaimers` | Limitations & Disclaimers | offline/UNVERIFIED status, no-investment-advice |

Rules:

- **All 14 are required.** `ReportService.build` raises
  `ReportError` when a required section's content is missing
  (unless `allow_missing=True`, which marks the report incomplete
  and renders an explicit `**UNEVALUABLE**` note for each gap).
- Absent inputs are rendered as explicit `unevaluable` markers —
  content is never fabricated to fill a section.
- Every report carries provenance: when `claims.registry` is
  available a `provenance` claim (`predicate=research_report`) is
  created and returned in `report.evidence_refs`; when
  `memory.fact_repository` is available a
  `research.report_published` fact is recorded against the subject.
