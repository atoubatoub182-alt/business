# AI OMAR Ω — Universal Financial Intelligence Platform

**Core Architecture (Phase 1.1) + AI Intelligence Core (Phase 1.2) +
Data Infrastructure (Phase 1.3) — implemented, integrated and tested.**

`omar_core` is the foundational runtime every AI OMAR Ω subsystem
builds on; `omar_ai` is the Phase 1.2 AI layer (provider architecture
with GPT-6 Astra integration, model routing, prompt/context/structured
intelligence, budget controls, reliability, caching, observability);
`omar_data` is the Phase 1.3 data layer: a real SQLite + filesystem
backend with repositories, schema/migrations, unified cache, vector
storage, versioning/provenance, integrity, backup/restore and
namespace security — integrated with the core engine and reusing the
AI cache (no duplicate storage or cache systems).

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

## Run the tests

```bash
pip install pytest               # test-only dependency
python -m pytest tests/ -q       # 1223 tests (435 core + 353 AI + 435 data)
python -m pytest tests/ -q -o addopts="" -k "data"   # data groups only
python -m pytest tests/test_data_performance.py -o addopts="" -s  # perf report
python docs/data/examples.py     # runnable data examples (ALL EXAMPLES OK)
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
- **Honest data** — PostgreSQL/Redis backends and embedding creation
  are never claimed working (interfaces exist, constructors refuse);
  performance claims come from measured runs with the environment
  recorded; backups are only trusted after a tested restore.
