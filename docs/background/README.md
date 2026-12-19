# Background Execution Infrastructure (Phase 1.7 — `omar_background`)

Reliable, persistent, observable background execution for AI OMAR Ω:
tasks, queues, workers, scheduling, workflows, a transactional outbox,
crash recovery and honest monitoring — built exclusively on
`omar_data` persistence (no second engine).

## Guides

| # | Guide | Covers |
|---|-------|--------|
| 1 | [architecture.md](architecture.md) | Package layout, components, data flow |
| 2 | [task-lifecycle.md](task-lifecycle.md) | 14 states, validated transitions, persistence |
| 3 | [queues.md](queues.md) | Admission, capacity, pause/drain, fairness, aging |
| 4 | [workers.md](workers.md) | Threading model, leases, fencing, heartbeats |
| 5 | [cancellation-timeouts.md](cancellation-timeouts.md) | Cooperative cancel, deadlines, orphan threads |
| 6 | [retry-failures.md](retry-failures.md) | Classification, backoff+jitter, dead letters |
| 7 | [scheduling.md](scheduling.md) | One-time/interval/hourly/daily/weekly, tz, missed runs |
| 8 | [workflows.md](workflows.md) | DAG validation, sequential/parallel/conditional/fan-out |
| 9 | [failure-policies.md](failure-policies.md) | 5 workflow failure policies + compensation |
| 10 | [outbox.md](outbox.md) | Durable bridge to the in-memory EventBus |
| 11 | [event-routes.md](event-routes.md) | External events → registered tasks, dedup, loop guard |
| 12 | [recovery.md](recovery.md) | Crash recovery, side-effect safety, recovery report |
| 13 | [monitoring.md](monitoring.md) | Metrics, honest health, thresholds |
| 14 | [security.md](security.md) | Registered handlers only, no pickle/eval, caps, audit |
| 15 | [persistence.md](persistence.md) | 15 tables, atomic claims, indexes, integrity |
| 16 | [configuration.md](configuration.md) | Settings, validation, restart-required flags |
| 17 | [public-api.md](public-api.md) | Module facade surface |
| 18 | [core-engine-integration.md](core-engine-integration.md) | Services, events, lifecycle order |
| 19 | [adapters.md](adapters.md) | Cross-module handlers (acquire/evidence/memory/ai/data/core) |
| 20 | [delivery-semantics.md](delivery-semantics.md) | at-most / at-least / effectively-once, documented |
| 21 | [limitations.md](limitations.md) | Honest limits (GIL, orphan threads, sync bus) |
| 22 | [examples.md](examples.md) | Runnable walkthrough index |
| — | [examples.py](examples.py) | 17 executed examples (offline, deterministic) |

## Quick start

```python
from omar_background import BackgroundModule

mod = BackgroundModule()          # register with the CoreEngine
mod.register_handler("report.build", build_report,
                     payload_required=("period",),
                     side_effect="idempotent")
res = mod.submit("report.build", {"period": "FY2025"},
                 priority="high")
# res.admitted / res.task_id — explicit admission, never silent
```

## Non-negotiables

* **Only registered, schema-validated handlers execute.** A task row
  can never name an import target; no `pickle`, no `eval`.
* **Every state change is persisted and transition-validated.**
* **Side effects are declared** (`pure` / `idempotent` /
  `at_most_once`); recovery never assumes an interrupted side effect
  is safe to repeat.
* **Delivery semantics are explicit** (see delivery-semantics.md).
