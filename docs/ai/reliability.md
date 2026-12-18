# Reliability

`omar_ai.reliability` + the service's fallback loop give the AI layer
bounded, observable failure handling.

## Timeouts

* Per-request `ChatRequest.timeout_seconds` (falls back to the
  provider's configured default) is passed to the transport as the
  socket timeout.
* `UrllibTransport` maps socket timeouts to `ProviderTimeoutError`
  and connection failures to `TransportError` — typed, so the retry
  policy can classify them.

## Retry & backoff (`RetryPolicy` / `Retrier`)

| Setting | Default |
|---|---|
| `max_attempts` | 3 |
| `base_delay` | 0.5 s (exponential ×2) |
| `max_delay` | 8 s cap |
| `jitter` | ±10 % |
| retryable | `ProviderRateLimitError`, `ProviderServerError`, `ProviderTimeoutError`, `TransportError` |

* `Retry-After` (from 429 responses) overrides the computed delay,
  capped by `max_delay`.
* Non-retryable errors propagate immediately (breaker still records).
* `RequestCancelledError` is never retried and never counts as a
  provider failure.
* Every retry emits `ai.request.retry` (attempt, delay, error).

Module config: `{"retry": {"max_attempts": 3, "base_delay": 0.5,
"max_delay": 8.0, "jitter": 0.1}}`.

## Circuit breaker (per provider)

```
CLOSED → (failures ≥ failure_threshold) → OPEN
OPEN → (recovery_seconds elapsed) → HALF_OPEN
HALF_OPEN → single probe: success → CLOSED | failure → OPEN
```

Defaults: **5 failures → OPEN, 30 s recovery, 1 probe**. While open,
calls fail fast with `CIRCUIT_OPEN` (no provider traffic). State per
provider is isolated and visible via `InferenceService.breaker_states()`
and `status()["breakers"]` (values `CLOSED|OPEN|HALF_OPEN`).

## Rate limiting

`SlidingWindowRateLimiter` (optional, `rate_limit_per_minute` config)
gates each provider; within-window waits are bounded by `max_delay`,
beyond that a typed `RATE_LIMITED` error is raised.

## Fallback & recovery

On failure the router's scored chain is walked (attempted candidates
excluded). Tier/cost-class changes are flagged `degraded` and warned
— see Model Routing. Exhaustion raises `FallbackExhaustedError` with
`attempts` and `last_error`. A provider that recovers (e.g. scripted
`fail_times` exhausted) serves again without restart, breaker
permitting.

## Response validation

* Empty text → warning.
* Structured requests: JSON-Schema validation with exactly **one**
  repair request (budgeted, uncached); persistent failure surfaces as
  warnings on the result (`structured parsing failed: …`) instead of
  fabricating data.
* Oversized responses (> `max_response_chars`, default 200 000) warn
  — never silently truncated.

## Partial responses & streaming

Streaming yields deltas as they arrive; a mid-stream failure raises
the typed error **after** the partial deltas were yielded, records an
error log, and caches nothing (no half-answers are stored). Streams
are not auto-restarted — the caller decides (a restart re-runs the
whole guarded request).

## Duplicate protection

Identical in-flight requests (same provider/model/messages/params/
schema/namespace) share one execution; joiners wait on the owner's
outcome and receive the same `AIResult` (re-stamped with their own
correlation id). Dedup is in-flight only — completed requests are
served from cache instead. `dedup_enabled: false` disables it.

## Cancellation

`CancellationToken` (threading.Event-based) is checked before the
provider call and between stream chunks. Cancelling raises
`RequestCancelledError`, emits `ai.request.cancelled`, records a
`cancelled` log, is never retried, and never trips a breaker.
