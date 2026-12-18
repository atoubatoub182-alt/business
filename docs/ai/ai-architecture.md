# AI Intelligence Core — Architecture

Phase 1.2 of AI OMAR Ω: a complete, integrated, tested AI subsystem
(`omar_ai/`) built **only** on Phase 1.1 (`omar_core/`). There is no
second core, no bypass of `ModuleContext`, and no shared global state.

## Layering

```
┌─────────────────────────────────────────────────────────────┐
│ omar_ai  (AI Intelligence Core)                             │
│                                                             │
│  module.py  AIIntelligenceModule (Phase 1.1 integration)    │
│     │  initialize()/activate()/shutdown()/health()           │
│     ▼                                                       │
│  service.py  InferenceService  ── the audited facade        │
│     │   route → cache → budget → dedup → retry/breaker      │
│     │   → provider → structured parse/repair → cost record  │
│     ▼                                                       │
│  router.py  prompts.py  context.py  structured.py           │
│  cost.py    tokens.py   cache.py   reliability.py           │
│  observability.py  orchestration.py  redaction.py           │
│     ▼                                                       │
│  providers/  base.py (AIProvider ABC)  registry.py          │
│              mock.py (tests/offline)   astra.py (GPT-6)     │
│     ▼                                                       │
│  transport.py  HttpTransport ABC + UrllibTransport (SSE)    │
└─────────────────────────────────────────────────────────────┘
              │  services / events / config / health
              ▼
┌─────────────────────────────────────────────────────────────┐
│ omar_core (Phase 1.1 — unchanged)                           │
│  CoreEngine · ModuleManager · ServiceRegistry · EventBus    │
│  DependencyManager · Config · health rollup                 │
└─────────────────────────────────────────────────────────────┘
```

## Request flow (`InferenceService.complete`)

1. **Budget deny-first** — `enforce_precheck()` before anything else
   (emergency stop / daily / global / request-count limits → typed errors).
2. **Route** (no I/O) — `ModelRouter.route()` returns a
   `RouteDecision` (provider, model, quality tier, reason, fallback
   chain, estimated cost) and records it with the monitor.
3. **Cache lookup** — skipped entirely when `require_fresh=True`;
   namespace-isolated; sensitive namespaces are never stored.
4. **Budget pre-check with estimate** — projected spend must fit.
5. **Dedup** — identical in-flight requests share one execution;
   joiners receive the same `AIResult` with their own correlation id.
6. **Guarded provider call** — per-provider circuit breaker, optional
   rate limiter, retry with bounded exponential backoff + jitter,
   `Retry-After` honored, cancellation checked.
7. **Fallback** — on failure the router's chain is walked; any
   fallback that changes quality tier or cost class is flagged
   `degraded` and warned (`route.used_fallback`), never silent.
8. **Structured parse** — JSON-Schema validation with exactly one
   repair attempt (itself budget-checked).
9. **Record** — budget (threshold alerts, auto-stop), usage tracker,
   monitor log (correlation id, latency, tokens, cost, redacted).
10. **Cache store** — unless `require_fresh` or a repair pass.
11. **`AIResult`** — text, route, usage, `CostEstimate`, warnings
    (estimated usage, degraded fallback, unpriced cost, repairs…).

## Module integration (real Phase 1.1 usage)

```python
from omar_core import CoreEngine
from omar_ai import AIIntelligenceModule, ChatRequest

engine = CoreEngine({"modules": {"ai.intelligence": {
    "providers": [{"id": "astra", "kind": "astra"}],
    "budget": {"global_limit_usd": 600.0, "daily_limit_usd": 20.0},
}}})
engine.register_module(AIIntelligenceModule())
engine.start()

inference = engine.get_service("ai.inference")
result = inference.complete(ChatRequest.of("hello"))
engine.stop()
```

* Services are registered through `context.register(...)` inside
  `initialize()` with `owner="ai.intelligence"` and interface checks.
* Events (`ai.*`) flow through `context.emit` and are redacted.
* Configuration comes from the module-scoped subtree only
  (`Config({"modules": {"ai.intelligence": {...}}})`).
* `health()` reports `OK` / `DEGRADED` (no provider, open breaker,
  budget stop) and never raises — provider trouble can never take
  the engine down.

## Service ids

| Service | Interface | Purpose |
|---|---|---|
| `ai.inference` | `InferenceService` | complete / stream / structured |
| `ai.providers` | `ProviderRegistry` | providers, capabilities, health |
| `ai.router` | `ModelRouter` | routing + fallback decisions |
| `ai.prompts` | `PromptManager` | templates, versions, rendering |
| `ai.context` | `ContextManager` | conversations, budgets, isolation |
| `ai.budget` | `BudgetController` | spend limits, alerts, stop |
| `ai.cache` | `ResponseCache` | version-aware response cache |
| `ai.monitor` | `AIMonitor` | logs, metrics, correlation ids |
| `ai.orchestration` | `CollaborationOrchestrator` | multi-model roles |

## Design rules

* **Stdlib only** — no runtime dependency was added.
* **Honesty** — estimates are flagged (`UsageSource.ESTIMATED`),
  provider balances are never claimed known, unavailable models are
  never advertised, confidence metadata is never treated as truth.
* **Deny-first** — budget and policy checks happen before I/O.
* **Bounded everything** — retries, log buffers, cache entries,
  dedup in-flight sets, pipeline steps and tokens are all capped.
