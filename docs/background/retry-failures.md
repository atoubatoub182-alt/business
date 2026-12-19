# Retry, failure classification & dead letters

## Classification first — never blind retries

`classify_failure(exc)` maps every failure to a
`FailureCategory`:

| category | examples | retried? |
|----------|----------|----------|
| `validation` | `TaskValidationError`, bad payload schema | no |
| `configuration` | `BackgroundConfigError` | no |
| `permanent` | handler bugs (`TypeError`, `ValueError`, …) | no |
| `transient` | `ConnectionError`, DB lock, `OSError` | yes |
| `provider_unavailable` | provider down signals | yes |
| `rate_limited` | 429 / RateLimit* errors, explicit `retry_after` | yes |
| `timeout` | execution deadline exceeded | yes |
| `worker_failure` | stale lease, worker crash markers | yes |
| `cancellation` | user/system cancel | no (→ cancelled) |
| `persistence` | storage failures | yes |
| `unknown` | everything else | yes (bounded) |

## Bounded backoff with jitter

`RetryPolicy(max_attempts, base_delay_seconds, max_delay_seconds,
jitter)` — exponential doubling, capped at `max_delay`, full
jitter ±`jitter` fraction (deterministic under an injected
`random_fn` for tests). An explicit `retry_after` hint on the
exception overrides the computed delay.

Attempt accounting: `attempt_count`/`max_attempts` on the task row;
`bg_task_attempts` records every attempt with outcome and error
category. **Exhaustion is exact**: `attempt >= max_attempts` →
`DEAD_LETTERED`, handler invocations == `max_attempts` (fault-test
asserted).

## The loop

```
RUNNING → RETRY_WAIT (next_retry_at persisted)
       → scheduler tick promotes due rows → QUEUED
```

Promotion lives in `Scheduler.promote_retries` (runs on every tick
and during recovery) — retries survive restarts because
`next_retry_at` is durable.

## Dead letters

`DEAD_LETTERED` tasks get a `bg_dead_letters` row (object_type
`task`, reason, category, bounded payload) + a
`background.task_dead_lettered` event. Manual re-queue
(`retry_task`, audited) is the escape hatch — automatic retries
never exceed the budget (no retry storms).
