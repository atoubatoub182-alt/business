# Model Routing

`omar_ai.router.ModelRouter` picks the provider/model for every
request and builds the fallback chain. **Every decision is explicit**
(`RouteDecision` with reason, tier, chain, estimated cost) and is
recorded by the monitor — routing is never invisible.

## Inputs

* **Task & complexity** — `TaskType` (`classify`, `extract`,
  `summarize`, `reason`, `code`, `research`, `validate`, `general`)
  and `Complexity` (`low`, `medium`, `high`).
* **Quality tiers** — models are annotated
  (`economy|standard|premium`) via module config `model_tiers`.
* **Capabilities** — requests with `json_schema` only consider models
  advertising `JSON_SCHEMA`/`JSON_OBJECT`.
* **Cost** — per-request estimate from the model's price card
  (planning assumption: 800 in / 500 out tokens).
* **Latency** — last observed latency per `provider/model` (from the
  monitor) feeds the score.
* **Health** — unavailable providers are skipped without I/O;
  open-circuit providers fail fast at the call stage.
* **Policy** — `RoutePolicy` (see below).
* **Budget** — a stopped budget yields *no candidates* at routing
  time as defence-in-depth (the typed budget error is raised first by
  the service).

## Scoring (adequacy model)

A tier that *meets* the demand scores 1.0, so cost breaks ties at the
required level instead of gold-plating:

| Demand | Met by | Effect |
|---|---|---|
| LOW (classify/extract/simple) | economy | cheapest wins |
| MEDIUM | standard | standard vs premium decided on cost |
| HIGH (+reason/research bump) | premium | quality wins |

Weights shift with `prefer`: `balanced` (default) · `cost` ·
`quality` · `latency`.

## Policy (`routing` config)

```json
{"routing": {
  "prefer": "balanced",
  "allow_fallback": true,
  "allowed_models": [], "allowed_providers": [],
  "max_cost_per_request_usd": null,
  "assignments": {"classify": "mock/mock-economy"},
  "tier_models": {}, "weights": {}
}}
```

* **Explicit selection** — `ChatRequest(model=..., provider=...)`
  bypasses scoring but is still validated (existence, allow-lists).
* **Assignments** — `task[.complexity] → "provider/model"` (or bare
  model). Invalid/unallowed assignments fall through to scoring.
* **Allow-lists & cost caps** filter candidates before scoring.

## Fallback chain & degradation

`route()` returns `fallback_chain` ordered by score (empty when
`allow_fallback=false`). On a provider failure the service walks the
chain, excluding anything already attempted. A fallback is marked

```python
decision.used_fallback   # executed off the primary
decision.degraded        # quality tier OR cost class changed
```

…and the `AIResult` carries the warning
`served by fallback <p>/<m>: quality or cost class changed`, plus an
`ai.route.fallback` event with `degraded: true|false`. When
`allow_fallback=false` the primary's failure is raised as-is —
**a substitution that changes quality or cost class never happens
silently**.

Exhausting the chain raises `FallbackExhaustedError` with the
attempt list and last error.

## Events & observability

* `ai.route.decided` — every decision (via monitor).
* `ai.route.fallback` — each failover with reason.
* `monitor.recent_routes` / `AIMonitor.record_route` keep the last 200
  decisions with correlation ids.
