# Rate Limiting & Budgets

`RateLimiter` enforces per-provider throttling, concurrency caps,
daily/global quotas, Retry-After cooldowns and an emergency stop.
**No unbounded polling; no paid calls without budget authorization;
acquisition never requires AI.**

## Configuration

Per-provider specs come from `ProviderMetadata.rate_limit`
(a `RateLimitSpec`):

```python
RateLimitSpec(
    requests=5,          # token-bucket capacity
    per_seconds=1.0,     # refill period
    daily_limit=500,     # rolling 24h cap per provider
    concurrency=2,       # simultaneous in-flight calls
    documented=False,    # True ONLY when official docs publish caps
    note="…",
)
```

`documented=False` means the numbers are conservative engine defaults,
**not** claims about the provider's real limits. Config override:

```json
{"data.acquisition": {"providers": {"frankfurter": {
  "rate_limit": {"requests": 10, "per_seconds": 1.0}
}}}}
```

A global spec (`rate_limit:` config block) caps the whole engine:
global token bucket, global daily quota, global concurrency.

## Acquire semantics

```python
limiter.acquire(provider_id, deadline=monotonic_ts, block=True)
with limiter.slot(provider_id):        # concurrency semaphore
    provider.call(...)
```

Order of gates: emergency stop → provider cooldown (`_blocked_until`)
→ token bucket → daily quota → global quota → stats.

* Bucket empty / cooldown active → `ProviderRateLimitError`
  (with `retry_after` when known).
* Daily/global quota exhausted → `ProviderQuotaExceededError`.
* `deadline` passed → raises instead of waiting forever —
  **callers never spin unbounded.**

## Retry-After & backoff (pipeline side)

* HTTP 429 with `Retry-After` → error carries the value; the limiter
  `penalize(provider, seconds)` and the pipeline sleeps **exactly the
  server hint** (capped at 1s per wait in-job).
* Transient errors (timeout/transport/5xx) → exponential backoff
  `backoff_delay(attempt, base=0.25, factor=2, max=30)` with the job
  deadline as the hard stop.
* Capability/config errors are **not** retried.

## Emergency stop

```python
limiter.emergency_stop("operator")
limiter.resume()
```

While stopped, every acquire raises `EmergencyStopError`; the pipeline
marks the current request `EMERGENCY_STOP` and cancels the remaining
requests in the job (failure isolation, no partial silent continues).

## Daily usage persistence

Quota counters live in-limiter (`snapshot()` exposes `daily_used`,
`daily_limit`, `cooldown_remaining`, `acquired/throttled/quota_hits`
per provider + global). Engine-side usage is observable through
`AcquireMonitor` (`rate_limited`, per-provider `throttled`).

## Dedup & cache-awareness

* In-job request dedup (identical `dedup_key` → one execution).
* Freshness-gated cache hits never reach the limiter (no wasted
  quota).
* Idempotency-key replays short-circuit before any provider call.
