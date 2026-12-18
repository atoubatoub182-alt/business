# AI OMAR Ω — Universal Financial Intelligence Platform

**Core Architecture (Phase 1.1) + AI Intelligence Core (Phase 1.2) —
implemented, integrated and tested.**

`omar_core` is the foundational runtime every AI OMAR Ω subsystem
builds on, and `omar_ai` is the Phase 1.2 AI layer built on it:
provider architecture with GPT-6 Astra integration, model routing,
prompt/context/structured-output intelligence, budget & cost controls
($600 mission ceiling), reliability guard rails, caching, multi-model
orchestration and observability.

Both packages are **standard-library only** (Python ≥ 3.10, no runtime
dependencies):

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

## Run the tests

```bash
pip install pytest          # test-only dependency
python -m pytest tests/ -q  # 788 tests (435 core + 353 AI)
python -m pytest tests/ -q -k ai   # AI groups only
python -m pytest tests/ -q -s      # includes performance measurements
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
