# AI OMAR Ω — Universal Financial Intelligence Platform

**Core Architecture (Phase 1.1) + AI Intelligence Core (Phase 1.2) +
Data Infrastructure (Phase 1.3) + Data Acquisition Engine
(Phase 1.4) + Evidence & Truth Infrastructure (Phase 1.5) —
implemented, integrated and tested.**

**Phase 2 (unified financial intelligence platform) implemented on
top of Phase 1 — six packages, no second frameworks:** `omar_finance`
(canonical instruments, Decimal money, market calendars, provider
capability declarations), `omar_market` (normalized OHLCV with raw
preservation, conflict accounting, measurable quality, explicit
availability, corporate actions), `omar_analysis` (explicit-formula
fundamentals, look-ahead-free technicals, valuations with visible
assumptions, classified macro relationships), `omar_news`
(normalization, dedup, entity extraction, sentiment with abstention,
confirmed-vs-rumor event classes, clustering/timeline, coverage,
alerts, archive), `omar_research` (composable AND/OR/NOT screening
with PASS/FAIL/UNEVALUABLE, evidence-based Shariah, research objects,
workflow orchestration, **14-section reports**), and
`omar_intelligence` (8 specialist agents strictly on `omar_ai` with a
non-bypassable budget, disagreement-preserving synthesis, 8 advanced
features: radar/ripple/xray/trap/whatif/timemachine/mirror/stress,
mission control). See `docs/phase2-final-report.md` for the full
20-section report and `examples/` for offline runnable walkthroughs.

`omar_core` is the foundational runtime every AI OMAR Ω subsystem
builds on; `omar_ai` is the Phase 1.2 AI layer (provider architecture
with GPT-6 Astra integration, model routing, prompt/context/structured
intelligence, budget controls, reliability, caching, observability);
`omar_data` is the Phase 1.3 data layer: a real SQLite + filesystem
backend with repositories, schema/migrations, unified cache, vector
storage, versioning/provenance, integrity, backup/restore and
namespace security — integrated with the core engine and reusing the
AI cache (no duplicate storage or cache systems); `omar_acquire` is
the Phase 1.4 acquisition layer: providers, instruments, a 14-stage
pipeline, normalization/quality/freshness, rate limits, provenance
(via `omar_data`), unified caching and honest provider statuses;
`omar_evidence` is the Phase 1.5 truth layer: typed evidence and
claims, source reliability with shared-upstream detection,
deterministic claim verification (a model can never verify itself),
conflict preservation, temporal as-of reconstruction and a bounded
evidence graph — all persisted through `omar_data`.

All three packages are **standard-library only** (Python ≥ 3.10, no
runtime dependencies):

| Component | Module | Responsibility |
|---|---|---|
| Central Core Engine | `omar_core.engine` | Bootstrap, lifecycle, coordination, health, diagnostics |
| Modular Architecture | `omar_core.module` | Module contracts, metadata, context (isolation boundary) |
| Service Registry | `omar_core.registry` | Registration, resolution, lifetimes, ownership, validation |
| Module Manager | `omar_core.manager` | Discovery, lifecycle orchestration, failure isolation, history |
| Dependency Manager | `omar_core.dependencies` | Graphs, deterministic plans, cycles, versions, propagation |
| AI Inference | `omar_ai.service` | Audited facade: route → cache → budget → dedup → guard → record |
| Providers | `omar_ai.providers` | `AIProvider` ABC, registry, mock, GPT-6 Astra adapter |
| Model Router | `omar_ai.router` | Task/quality/cost/health scoring, explicit fallback chains |
| Prompts & Context | `omar_ai.prompts` / `context` | Versioned templates, injection boundaries, isolated budgets |
| Cost Intelligence | `omar_ai.cost` | $600/daily/request limits, alerts, emergency stop, forecasts |
| Reliability | `omar_ai.reliability` | Retry/backoff, circuit breaker, dedup, cancellation |
| Observability | `omar_ai.observability` | Correlation ids, latency/token/cost metrics, redaction |
| Database Engine | `omar_data.database` | SQLite WAL backend, transactions/savepoints, typed errors, health |
| Repository | `omar_data.repository` | Typed CRUD, bulk, pagination, filters, OCC, soft delete |
| Schema & Migrations | `omar_data.schema` / `migrations` | DDL, drift detection, ordered atomic migrations, checksums |
| File Storage | `omar_data.storage` | Atomic SHA-256 storage, quotas, retention, verification |
| Unified Cache | `omar_data.cache` | One cache: wraps the AI `ResponseCache`, namespaces, single-flight |
| Vector Storage | `omar_data.vectors` | Local exact cosine/dot top-K, metadata filters, dimension guards |
| Versioning & Provenance | `omar_data.versioning` | Versions, lineage, event-vs-ingestion time, immutable audit |
| Integrity & Quality | `omar_data.integrity` | Money/Decimal, validation, quarantine, quality reports |
| Backup & Recovery | `omar_data.backup` | Consistent snapshots, checksums, verified restore, retention |
| Security & Isolation | `omar_data.security` | Namespace boundaries, classification, redaction, limits |
| Data Module | `omar_data.module` | `DataInfrastructureModule` — 12 `data.*` services on CoreEngine |
| Acquisition Engine | `omar_acquire.module` | `DataAcquisitionModule` — `acquisition.*` services, lifecycle, events |
| Providers & Discovery | `omar_acquire.providers` | `DataProvider` ABC, registry/factory, capability discovery, honesty ladder |
| Instrument Registry | `omar_acquire.instruments` | Canonical IDs, exchanges, aliases, collision/ambiguity rules |
| Normalization | `omar_acquire.normalization` | Central checks: decimal/currency/tz/units/field maps/outliers/nulls |
| Quality Engine | `omar_acquire.quality` | 8 statuses, cross-source comparison, shared-upstream honesty |
| Pipeline | `omar_acquire.orchestration` | 14-stage jobs, retries, cancellation, dedup, idempotency, correlation |
| Rate Limits | `omar_acquire.ratelimit` | Buckets, quotas, concurrency, Retry-After, emergency stop |
| Acquisition Store | `omar_acquire.store` | 5 schemas over omar_data (prices/records/jobs/freshness/instruments) |
| Evidence & Truth Module | `omar_evidence.module` | `EvidenceTruthModule` — `evidence.*` services, events, honest health |
| Evidence/Claim Models | `omar_evidence.models` | Typed records: hashes, tz-aware time, Decimal-safe values, revisions |
| Claim Verifier | `omar_evidence.verification` | 18-step deterministic pipeline, 11 statuses, named rules |
| Source Intelligence | `omar_evidence.sources` | 10-dimension reliability, shared upstreams, three-valued independence |
| Conflict Engine | `omar_evidence.conflicts` | Comparability-first detection, append-only lifecycle |
| Temporal Truth | `omar_evidence.temporal` | As-of queries, snapshots, revision chains, no look-ahead |
| Evidence Graph | `omar_evidence.graph` | Persistent edges, bounded/cycle-safe traversal, integrity checks |
| Confidence | `omar_evidence.confidence` | Explainable dimensions, versioned policy, withheld when sparse |

## Quick start

```python
from omar_core import CoreEngine, Module, ModuleMetadata, DependencySpec

class DataProvider(Module):
    metadata = ModuleMetadata(
        id="data.provider",
        name="Data Provider",
        version="1.0.0",
        capabilities=("data:ingest",),
    )

    def initialize(self, context):
        self.context = context
        context.register("data.feed", dict)          # singleton service

class ResearchEngine(Module):
    metadata = ModuleMetadata(
        id="research.engine",
        name="Research Engine",
        version="1.0.0",
        dependencies=(
            DependencySpec("data.provider"),                  # module dep
            DependencySpec("data.feed", kind="service"),      # service dep
        ),
    )

    def initialize(self, context):
        self.feed = context.resolve("data.feed")

engine = CoreEngine({"core": {"log_level": "INFO"}})
engine.register_module(DataProvider)
engine.register_module(ResearchEngine)

health = engine.start()        # validates plan, inits in dependency order
print(engine.state, health.status)
engine.suspend_module("research.engine", "maintenance")
engine.resume_module("research.engine")
engine.stop()                  # reverse-order, aggregated failures
```

## Quick start — AI Intelligence Core

```python
from omar_core import CoreEngine
from omar_ai import AIIntelligenceModule, ChatRequest

engine = CoreEngine({"modules": {"ai.intelligence": {
    "providers": [{"id": "astra", "kind": "astra"}],   # needs OPENAI_API_KEY
    "budget": {"global_limit_usd": 600.0, "daily_limit_usd": 20.0},
}}})
engine.register_module(AIIntelligenceModule())
engine.start()

inference = engine.get_service("ai.inference")
result = inference.complete(ChatRequest.of("hello"))
print(result.model, result.cost.usd, result.warnings)
engine.stop()
```

Offline development uses the mock provider (`{"kind": "mock"}`) — it
is never registered by default, so mock output can never be mistaken
for real model results.

## Quick start — Data Infrastructure

```python
from omar_core import CoreEngine
from omar_data import DataInfrastructureModule, ColumnDef, TableSchema

engine = CoreEngine({"modules": {"data.infrastructure": {}}})
engine.register_module(DataInfrastructureModule())
engine.start()

repos = engine.get_service("data.repository")
schema = TableSchema(
    name="accounts",
    columns=(
        ColumnDef("id", "TEXT", primary_key=True),
        ColumnDef("namespace", "TEXT", nullable=False),
        ColumnDef("name", "TEXT", nullable=False),
    ),
)
repo = repos.create(schema, namespace="finance")   # DDL applied
repo.insert({"id": "a1", "name": "Operating"})
print(repo.get("a1"))
engine.stop()
```

Honest status: SQLite database, file storage, cache, vector store,
migrations, backup/restore all **work locally and are tested**.
PostgreSQL and Redis are *declared interfaces only* (constructors
refuse — no server exists here), and embeddings are never invented
(no provider is connected). See [docs/data/README.md](docs/data/README.md).

## Quick start — Data Acquisition Engine

```python
from omar_core import CoreEngine
from omar_data import DataInfrastructureModule
from omar_acquire import DataAcquisitionModule, AcquisitionRequest
from omar_acquire.types import DataCategory

engine = CoreEngine({"modules": {
    "data.infrastructure": {},
    "data.acquisition": {
        "providers": {"mock": {}},          # offline test provider
        "instruments": [{"symbol": "AAPL", "asset_class": "equity",
                         "exchange": "NASDAQ"}],
    },
}})
engine.register_module(DataInfrastructureModule())
engine.register_module(DataAcquisitionModule())
engine.start()                              # providers stay IMPLEMENTED

acq = engine.get_service("acquisition.engine")
inst = engine.get_service("acquisition.instruments").resolve(
    "AAPL", exchange="NASDAQ")
report = acq.run([AcquisitionRequest(
    category=DataCategory.MARKET_DATA, instrument=inst,
    provider_id="mock", force=True)])
print(report.status, report.outcomes[0].quality)   # COMPLETED VALIDATED
engine.stop()
```

Honest status: the pipeline, providers, normalization, quality,
freshness, rate limits, provenance, cache and security are
**implemented and tested offline** (404 tests). Live connectivity to
financial APIs is **not demonstrated in this sandbox** (egress
blocked) and no provider is reported operational because its adapter
exists — see [docs/acquire/limitations.md](docs/acquire/limitations.md).

## Quick start — Evidence & Truth Infrastructure

```python
from omar_core import CoreEngine
from omar_data import DataInfrastructureModule
from omar_evidence import EvidenceTruthModule, EvidenceType, ClaimCategory

engine = CoreEngine({"modules": {
    "data.infrastructure": {},
    "evidence.truth": {},
}})
engine.register_module(DataInfrastructureModule())
engine.register_module(EvidenceTruthModule())
engine.start()

registry = engine.get_service("evidence.registry")
registry.record(
    evidence_type=EvidenceType.REGULATORY_FILING,
    source_id="sec_edgar",
    payload={"filing_id": "x-1", "value": "98000000000"},
    acquired_at="2026-12-18T10:00:00+00:00",
    subject="equity:NASDAQ:AAPL", metric="net_income",
    value="98000000000", period="FY2025")

verifier = engine.get_service("claims.verifier")
claim, _ = engine.get_service("claims.registry").create(
    text="AAPL net income was 98000000000 in FY2025",
    category=ClaimCategory.FUNDAMENTAL,
    subject="equity:NASDAQ:AAPL", predicate="net_income",
    value="98000000000", currency="USD",
    period_start="2025-01-01T00:00:00+00:00",
    period_end="2025-12-31T00:00:00+00:00")
assessment = verifier.verify(claim, as_of="2026-12-18T12:00:00+00:00")
print(assessment.status)   # verified — authoritative primary source
engine.stop()
```

Honest status: verification, conflicts, temporal reconstruction,
graph, confidence and security are **implemented and tested
offline** (174 tests). Live AI extraction is optional and not
tested against a real model here; see
[docs/evidence/limitations.md](docs/evidence/limitations.md).

## Run the tests

```bash
pip install pytest               # test-only dependency
python -m pytest tests/ -q -o addopts=""    # 1801 tests (435 core + 353 AI + 435 data + 404 acquisition + 174 evidence)
python -m pytest tests/ -q -o addopts="" -k "data"   # data groups only
python -m pytest tests/ -q -o addopts="" -k "acquire" # acquisition groups only
python -m pytest tests/ -q -o addopts="" -k "evidence" # evidence groups only
python -m pytest tests/test_data_performance.py -o addopts="" -s  # perf report
python docs/data/examples.py     # runnable data examples (ALL EXAMPLES OK)
python docs/acquire/examples.py  # runnable acquisition examples (ALL EXAMPLES OK)
python docs/evidence/examples.py  # runnable evidence examples (ALL EXAMPLES OK)
```

## Documentation

| Guide | Contents |
|---|---|
| [docs/core-architecture.md](docs/core-architecture.md) | Architecture overview, component diagram, integration flow |
| [docs/module-development-guide.md](docs/module-development-guide.md) | Writing modules: metadata, hooks, context API, isolation rules |
| [docs/service-registry.md](docs/service-registry.md) | Registration, lifetimes, ownership, validation, removal |
| [docs/dependency-management.md](docs/dependency-management.md) | Dependency specs, resolution plans, errors, determinism |
| [docs/lifecycle.md](docs/lifecycle.md) | Module and core state machines, valid transitions |
| [docs/integration-examples.md](docs/integration-examples.md) | Runnable end-to-end examples |
| [docs/testing.md](docs/testing.md) | Test layout, how to run, failure injection, performance results |
| [docs/ai/ai-architecture.md](docs/ai/ai-architecture.md) | AI layering, request flow, module integration, service ids |
| [docs/ai/provider-integration.md](docs/ai/provider-integration.md) | Provider interface, registry, capabilities, health |
| [docs/ai/gpt-6-astra.md](docs/ai/gpt-6-astra.md) | Verified GPT-6 Astra spec & configuration (live connection unverified here) |
| [docs/ai/model-routing.md](docs/ai/model-routing.md) | Routing scoring, policy, fallback & degradation flags |
| [docs/ai/prompt-management.md](docs/ai/prompt-management.md) | Versioned templates, injection boundary, prompt tests |
| [docs/ai/context-management.md](docs/ai/context-management.md) | Conversation isolation, budgets, relevance, expiry |
| [docs/ai/cost-controls.md](docs/ai/cost-controls.md) | $600 budget, limits, alerts, emergency stop, honest forecasts |
| [docs/ai/reliability.md](docs/ai/reliability.md) | Timeouts, retry, circuit breaker, dedup, cancellation |
| [docs/ai/security.md](docs/ai/security.md) | Credentials, redaction, isolation, injection, spend safety |
| [docs/ai/testing.md](docs/ai/testing.md) | The 17 AI test groups and offline principles |
| [docs/ai/examples.md](docs/ai/examples.md) | 11 runnable AI examples |
| [docs/data/README.md](docs/data/README.md) | Data layer index + honest-status table |
| [docs/data/architecture.md](docs/data/architecture.md) | `omar_data` layout, module wiring, config, design rules |
| [docs/data/database-engine.md](docs/data/database-engine.md) | SQLite backend, transactions, error mapping, Postgres stub |
| [docs/data/repository.md](docs/data/repository.md) | Typed CRUD, filters, pagination, OCC, soft delete |
| [docs/data/schema-migrations.md](docs/data/schema-migrations.md) | TableSchema, DDL, drift, migration guarantees |
| [docs/data/storage.md](docs/data/storage.md) | Atomic file storage, checksums, quotas, retention |
| [docs/data/cache.md](docs/data/cache.md) | Unified cache over the AI ResponseCache, isolation, stampede |
| [docs/data/vectors.md](docs/data/vectors.md) | Local vector store, search accuracy, no-invented-embeddings |
| [docs/data/versioning.md](docs/data/versioning.md) | Versions, lineage, event-vs-ingestion time, snapshots |
| [docs/data/provenance.md](docs/data/provenance.md) | Immutable audit, source attribution, redacted events |
| [docs/data/backup-recovery.md](docs/data/backup-recovery.md) | Verified backup/restore, runbook, retention |
| [docs/data/security.md](docs/data/security.md) | Namespaces, classification, redaction, limits, path safety |
| [docs/data/performance.md](docs/data/performance.md) | Measured numbers + environment (no assumed figures) |
| [docs/data/testing.md](docs/data/testing.md) | The 29 data test groups and failure-injection approach |
| [docs/data/examples.md](docs/data/examples.md) | Verified runnable examples (`docs/data/examples.py`) |
| [docs/acquire/README.md](docs/acquire/README.md) | Acquisition index, quickstart, honest status table |
| [docs/acquire/architecture.md](docs/acquire/architecture.md) | 14-stage pipeline, module wiring, services, config |
| [docs/acquire/providers.md](docs/acquire/providers.md) | Provider catalog, verification dates, rejections |
| [docs/acquire/instruments.md](docs/acquire/instruments.md) | Canonical IDs, collisions, aliases |
| [docs/acquire/normalization.md](docs/acquire/normalization.md) | Central normalization rules and strictness |
| [docs/acquire/quality.md](docs/acquire/quality.md) | Quality statuses, cross-source comparison |
| [docs/acquire/freshness.md](docs/acquire/freshness.md) | Policies, conditional refresh, stale detection |
| [docs/acquire/rate-limits.md](docs/acquire/rate-limits.md) | Buckets, quotas, Retry-After, emergency stop |
| [docs/acquire/orchestration.md](docs/acquire/orchestration.md) | Jobs, retries, dedup, idempotency, events |
| [docs/acquire/provenance.md](docs/acquire/provenance.md) | Provenance via omar_data (no reimplementation) |
| [docs/acquire/storage-cache.md](docs/acquire/storage-cache.md) | 5 schemas + unified DataCache policies |
| [docs/acquire/security.md](docs/acquire/security.md) | Secrets, SSRF policy, untrusted content |
| [docs/acquire/observability.md](docs/acquire/observability.md) | Monitor, health, status reports, events |
| [docs/acquire/integration.md](docs/acquire/integration.md) | CoreEngine registration and configuration |
| [docs/acquire/testing.md](docs/acquire/testing.md) | The 31 acquisition test groups, offline rules |
| [docs/acquire/performance.md](docs/acquire/performance.md) | Measured numbers + environment |
| [docs/acquire/limitations.md](docs/acquire/limitations.md) | Honest availability, unimplemented items |
| [docs/evidence/README.md](docs/evidence/README.md) | Evidence index, quickstart, honest status |
| [docs/evidence/architecture.md](docs/evidence/architecture.md) | Module wiring, services, event flow |
| [docs/evidence/evidence-model.md](docs/evidence/evidence-model.md) | EvidenceRecord, types, hashes, integrity |
| [docs/evidence/claims.md](docs/evidence/claims.md) | ClaimRecord, 11 statuses, transitions |
| [docs/evidence/source-reliability.md](docs/evidence/source-reliability.md) | 10 dimensions, shared upstreams, independence |
| [docs/evidence/verification.md](docs/evidence/verification.md) | 18-step pipeline, status rules |
| [docs/evidence/contradictions.md](docs/evidence/contradictions.md) | Comparability first, conflict lifecycle |
| [docs/evidence/temporal.md](docs/evidence/temporal.md) | As-of queries, snapshots, no look-ahead |
| [docs/evidence/graph.md](docs/evidence/graph.md) | Relationships, bounded traversal |
| [docs/evidence/confidence.md](docs/evidence/confidence.md) | Explainable dimensions, versioned policy |
| [docs/evidence/financial-domain.md](docs/evidence/financial-domain.md) | Six extensible validators |
| [docs/evidence/ai-boundaries.md](docs/evidence/ai-boundaries.md) | What AI may/may not do |
| [docs/evidence/security.md](docs/evidence/security.md) | Untrusted content, secrets, bounds |
| [docs/evidence/persistence.md](docs/evidence/persistence.md) | 12 schemas over omar_data |
| [docs/evidence/api.md](docs/evidence/api.md) | Services and method surface |
| [docs/evidence/integration.md](docs/evidence/integration.md) | CoreEngine registration + config |
| [docs/evidence/testing.md](docs/evidence/testing.md) | The 17 evidence test groups |
| [docs/evidence/limitations.md](docs/evidence/limitations.md) | Honest scope boundaries |

## Design principles

- **Explicit lifecycle** — every state change is validated; invalid
  transitions raise, never silently pass.
- **Failure isolation** — an optional module failure never crashes
  unrelated modules; critical failures roll back safely.
- **No hidden global state** — each `CoreEngine` owns its registry,
  event bus, config and manager.
- **Deterministic** — dependency plans are stable across runs and
  insertion orders; shutdown is reverse-start order.
- **Secure by default** — metadata validation, reserved service
  namespaces, resource limits, secret redaction in all diagnostics.
- **Honest AI** — estimated usage is flagged, provider balances are
  never claimed known, unavailable models are never advertised,
  confidence metadata is never treated as truth, and quality/cost
  changing fallbacks are always visible.
- **Honest acquisition** — a provider adapter never counts as a live
  connection (statuses advance only through observed success), delayed
  data is labeled delayed, missing values are never zero-filled,
  shared upstream sources are never treated as independent votes, and
  live availability is reported separately from architecture
  readiness.
- **Honest evidence** — authentic sources support claims; they do not
  make them true. Copies sharing an upstream never count as
  independent confirmation, historical assessments never use
  future information, AI output can never verify itself, and
  contradictions are preserved with their competing values intact.
- **Honest data** — PostgreSQL/Redis backends and embedding creation
  are never claimed working (interfaces exist, constructors refuse);
  performance claims come from measured runs with the environment
  recorded; backups are only trusted after a tested restore.
