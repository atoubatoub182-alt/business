# CoreEngine integration

## Registration

```python
engine.register_module(BackgroundModule())
```

Module: `id="background"`, `version 1.0.0`, `critical=false`
(optional — a failure leaves the engine DEGRADED, never blocks
other modules), `dependencies=["data.infrastructure"]` (module id
that provides the engine), capabilities
`background.tasks:submit|cancel|retry|info`,
`background.queues:manage`, `background.scheduler:manage`,
`background.workflows:manage`, `background.outbox:manage`.

`ServiceLifetime.SINGLETON` in `_build`; `start()` acquires the
service and activates; `stop()` shuts down first (service cache
clears on registry stop → no dangling thread).

## Services

| service | type |
|---------|------|
| `background.engine` | `BackgroundEngineFacade` (public API) |
| `background.registry` | `TaskRegistry` |
| `background.queues` | `QueueManager` |
| `background.scheduler` | `Scheduler` |
| `background.workflows` | `WorkflowEngine` |
| `background.outbox` | `OutboxManager` |
| `background.monitor` | `BackgroundMonitor` |
| `background.workers` | `WorkerManager` |

## Events

Outbound (all durable via the outbox unless noted): `created`,
`queued`, `scheduled`, `claimed`, `started`, `succeeded`, `failed`,
`cancelled`, `timeout`, `retry_scheduled`, `dead_lettered`,
`lease_expired`, `stale_write_rejected`, `queue.paused/resumed/
drained/created`, `schedule.fired/skipped/removed/error`,
`workflow.started/advanced/completed/failed/blocked`,
`workflow.compensation_enqueued`, `route.added`,
`task_dead_lettered`, `task_recovered`,
`outbox_delivered/outbox_failed/outbox_dead_lettered/outbox_replayed`,
`recovery_completed`, `emergency_paused/resumed`,
`admission_rejected`, `module.*`. Topics are
`background.<event>`.

Inbound: a wildcard bus subscriber drives routes
(event-routes.md). Handlers never receive the bus — they get
`TaskContext` only.

## Lifecycle order (engine-managed)

`initialize → build → activate → (start) … (stop) → shutdown →
deactivate → dispose`; background's `activate` runs **recovery
first**, then scheduler/outbox dispatchers, then workers; `stop`
pauses intake, cancels tokens, stops threads (bounded), final
outbox drain, `shutdown` emits `module.stopped`. Services are
resolved lazily, so registration order with other modules never
matters (`_LazyServices`).

## Health aggregation

`mod.health()` is what the core collects per module; DEGRADED from
this module reflects (documented) conditions: emergency pause,
aged-but-bounded backlog, dead letters over soft threshold,
outbox backlog, schedule errors.
