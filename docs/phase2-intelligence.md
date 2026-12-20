# Phase 2 Intelligence: Agents & Advanced Features

## The 8 specialist agents (`omar_intelligence`)

All agents run exclusively through `ai.inference` (omar_ai) — the
budget controller, router, cache and audit therefore cannot be
bypassed. Agent ids are asserted against `AGENTS` by
`tests/test_phase2_docs_match.py`.

| Agent id | Role |
|----------|------|
| `market_analyst` | price history, data quality, technicals |
| `fundamental_analyst` | fundamentals and valuation (assumptions echoed) |
| `macro_analyst` | observed/theoretical/statistical/hypothesis classes |
| `news_analyst` | clusters, event categories, confirmed-vs-rumor |
| `risk_manager` | risk synthesis grounded in inputs |
| `shariah_advisor` | evidence-based screen interpretation (no fatwa) |
| `strategy_analyst` | cross-cutting analytical stance — never orders |
| `synthesis_editor` | final synthesis that preserves disagreements |

Output contract (shared): `position`, `confidence`, `key_points`,
`risks`, `evidence_refs`, `disagrees_with`.

Failure semantics (first-class, never hidden):

- AI module absent → run `blocked` ("ai.inference unavailable").
- Budget stopped/denied → run `blocked` with the budget reason.
- Provider error → run `failed` with the error.
- Response not satisfying the contract → run `ok` with
  `output=None` and the raw text kept verbatim (never coerced).

Synthesis is a deterministic merge: distinct positions become
`disagreements` (grouped, verbatim), identical positions become
`agreements` (only with ≥2 parsed agents), and blocked/failed/
unparsed agents are listed explicitly.

## The 8 advanced features (`intelligence.features`)

Feature ids are asserted against `FEATURE_IDS` by
`tests/test_phase2_docs_match.py`.

| Feature id | What it does |
|------------|--------------|
| `radar` | observed signals from recent news, large bar moves and open conflicts (each with evidence) |
| `ripple` | related subjects via co-mention clusters and stored-return correlation (association, not causation) |
| `xray` | transparent single-subject breakdown — every fact names its source service |
| `trap` | misleading patterns: stale data, unresolved conflicts, single source, rumor-only coverage, unevaluable screens |
| `whatif` | valuation wacc/growth perturbation grid over stated base assumptions |
| `timemachine` | as-of reconstruction using only data ≤ `as_of` (no look-ahead) |
| `mirror` | cross-source divergence report — disagreements preserved, never silently resolved |
| `stress` | threshold shocks (Shariah ratios +pp, DCF wacc +bp) and verdict flips |

Rules: features whose required services are absent return
`status=unavailable` with `missing_services` (except `xray`, which
always runs and reports absent sources as facts). No feature
forecasts, trades, or invents inputs.

## Mission control (`intelligence.mission_control`)

Observed snapshot only: fleet definitions, `ai.inference`
availability, `ai.budget` snapshot/stop state, recent mission
outcomes, run totals and observed cost. Notes state explicitly that
agent runs flow only through `ai.inference` and that BLOCKED runs
are first-class outcomes.
