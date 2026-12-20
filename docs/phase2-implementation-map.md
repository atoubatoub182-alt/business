# Phase 2 Implementation Map

Built from repository inspection at `a8fcb36` (clean tree, 2394
tests green). Phase 1 contracts are reused, never replaced.

## Verified Phase 1 integration points

| Need | Existing service / API | Used by |
|------|------------------------|---------|
| Persistence | `ctx.resolve("data.repository") → RepositoryFactory.create(TableSchema, namespace=…)` (evidence/store.py pattern); `FilterSpec(op=eq/ne/lt/lte/gt/gte/in/like)`, `SortSpec`, `PageRequest/PageResult` | every Phase-2 store |
| Acquisition providers | `acquisition.registry` → `ProviderRegistry.discover/select/status_report/all`; `ProviderCapabilities`, `ProviderMetadata`, `DataProvider.get_*` typed capability methods; `ProviderResult(records, source)` | capability registry, market/news ingestion |
| Instruments (transport) | `acquisition.instruments` → `InstrumentRegistry`, `Instrument.create`, `canonical_instrument_id` = `<asset>:<EXCH>:<SYM>` | canonical id format, provider requests |
| Evidence | `claims.registry.create(*, text, category, subject, predicate, …) → (ClaimRecord, created)`; `claims.verifier.verify`; `ClaimCategory` (market_data/famental/economic/disclosure/news/shariah/provenance/comparative) | provenance claims, research conclusions |
| Memory | `memory.entity_registry` (`create`, `add_identifier`, `find_by_identifier`, `resolve_or_create_instrument`), `memory.fact_repository.record`, `memory.relationship_repository`, `memory.event_repository` | instrument↔entity linkage, research history |
| AI | `ai.inference.complete(ChatRequest.of(text, system=…, json_schema=…)) → AIResult`; `ai.budget` (enforced inside complete — non-bypassable) | multi-agent intelligence |
| Background | `background.engine` facade: `register_handler/submit/start_workflow/create_schedule/add_route` | long-running research jobs |
| Core lifecycle | `Module`, `ModuleMetadata`, `DependencySpec`, `ctx.register(name, factory, lifetime, interface)`, `ModuleHealth`, `context.emit` | every new module |

## Package consolidation (mission allows)

6 packages replace the 10 proposed boundaries — fewer lifecycle
seams, no duplicated engines:

| Package | Module id | Groups | Services |
|---------|-----------|--------|----------|
| `omar_finance` | `finance.core` | A (instruments, asset classes, money, calendars, provider capability declarations) | `finance.instruments`, `finance.calendars`, `finance.capabilities` |
| `omar_market` | `market.data` | B (OHLCV, normalization, quality, availability, corporate actions) | `market.bars`, `market.quality`, `market.actions`, `market.availability` |
| `omar_analysis` | `analysis.engine` | C+D+E+F (fundamentals, technicals, valuation, macro) | `analysis.fundamentals`, `analysis.technical`, `analysis.valuation`, `analysis.macro` |
| `omar_news` | `news.intelligence` | G (ingestion, extraction, classification, dedup, timelines) | `news.intelligence`, `news.sources`, `news.alerts`, `news.coverage` |
| `omar_research` | `research.engine` | H+17 (screening, research objects, orchestration, reports) | `research.screening`, `research.objects`, `research.orchestrator`, `research.reports` |
| `omar_intelligence` | `intelligence.research` | I+J (8 agents + synthesis; radar/ripple/xray/trap/whatif/timemachine/mirror/stress) | `intelligence.agents`, `intelligence.service`, `intelligence.features`, `intelligence.mission_control` |

Dependency DAG (no cycles):
`finance → (data, acquire-types, evidence?, memory?)`;
`market → finance`; `analysis → market+finance`;
`news → finance+acquire`; `research → market+analysis+news+finance+background`;
`intelligence → research+ai`.

## Cross-cutting integration (implemented + tested)

| Seam | How Phase 2 uses it | Test |
|------|---------------------|------|
| Memory | instrument ↔ entity linkage at registration; `research.report_published` facts; `intelligence.mission_status` facts | `tests/test_phase2_integration.py` |
| Evidence | identity provenance claims (Group A); per-report `research_report` provenance claim in `report.evidence_refs` | `tests/test_phase2_integration.py` |
| Background | `research.orchestrator.submit_workflow` → `background.engine` (`research.workflow` handler registered at admission, `payload, context` signature) | `tests/test_phase2_integration.py` |
| AI | all agent runs through `ai.inference`; budget stop checked at service boundary AND inside `complete` | `tests/test_intelligence_agents.py`, `tests/test_phase2_security.py` |
| Capabilities | `finance.capabilities.status_report()` declares per-provider `live_status: UNVERIFIED` offline (no live probes) | `tests/test_phase2_integration.py` |

## Docs ↔ code

`tests/test_phase2_docs_match.py` asserts the documented ids
(14 report sections, 8 agents, 8 features, service names) exist in
the implementation, and `docs/phase2-report-sections.md` +
`docs/phase2-intelligence.md` describe the shipped behaviour.

Offline examples: `examples/` (4 scripts + README), all network-free.

## Key decisions

1. **Canonical id** = `<finance_asset_class>:<EXCHANGE>:<SYMBOL>`
   (same 3-part shape as `omar_acquire` so `memory.
   resolve_or_create_instrument` conventions and provider
   `Instrument` objects interoperate; explicit EntityType mapping
   for classes memory's default coercion gets wrong, e.g.
   `macro → economic_indicator`).
2. **No second engines**: all persistence via `omar_data`
   repositories (namespace per package), events via core bus,
   jobs via `omar_background`, inference via `omar_ai`.
3. **Decimal everywhere** for money/ratios; floats only where the
   domain is inherently real (indicators are Decimal-computed too —
   deterministic `float` inputs quantized at the boundary).
4. **Live providers stay UNVERIFIED** offline; contract tests use
   the existing `mock` provider + documented fixtures.
5. **No real-money execution** — read-only research surfaces only.
