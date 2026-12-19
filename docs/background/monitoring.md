# Monitoring & honest health

## Metrics (`mod.snapshot()`)

* `tasks.by_status` — live counts across all 14 states + total +
  `oldest_queued_seconds` (backlog age);
* `queues[]` — per-queue depth/capacity/state/backpressure +
  admission rejections;
* `workers` — started/active/idle/threads_alive/paused,
  utilization, claimed_total, in-flight, last-20 dispatch log;
* `scheduler` — counts by state, fired/skipped totals, running;
* `workflows` — running count, advancement totals, limits;
* `outbox` — delivered/failed/dead/pending, running;
* `reliability.metrics` — enqueued, completed, failed, retried,
  cancelled, timed_out, dead_lettered, interrupted, recovery_runs,
  outbox counters, admission_rejected, lease_expiries,
  **stale_writes_rejected**, avg_completion_ms,
  throughput_per_second, last_error;
* `recent_events` — last 20 engine events (bounded).

Event counters are updated from the emit path
(`monitor.on_event`), so they reflect real lifecycle occurrences —
including failures.

## Health (`mod.health()` → `ModuleHealth`)

Checks (each `{name, healthy, detail}`):

| check | healthy when |
|-------|--------------|
| `queue_backlog` | oldest queued ≤ `max_pending_age_seconds` (300s default) |
| `dead_letters` | count ≤ `max_dead_letters` (100 default) |
| `workers` | started ⇒ at least one live thread |
| `emergency_pause` | not paused (pause ⇒ DEGRADED) |
| `outbox_backlog` | pending ≤ 1000 |
| `schedules` | no schedule in `error` state |

Status mapping: any hard failure → `FAILED`; only soft signals
(pause, aged-but-bounded backlog) → `DEGRADED`; else `OK`.
An uninitialized/failed module reports `FAILED` with its init error
— never `OK` by default.

## Honesty rules

* thresholds are configuration, not vibes — tests flip them
  (`_max_dlq = 0`) and assert the health change;
* health never claims healthy while a required component is down;
* `last_error` surfaces the most recent failure message.
