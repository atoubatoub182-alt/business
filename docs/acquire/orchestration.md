# Orchestration

`AcquisitionEngine.run(requests, *, correlation_id, idempotency_key,
timeout_seconds, force)` executes a batch through the 14-stage
pipeline (see [architecture.md](architecture.md)).

## Request & outcome

```python
AcquisitionRequest(
    category=DataCategory.MARKET_DATA,
    instrument=inst,              # required for market/fundamentals/…
    query={"indicator": "gdp"},   # macro/news parameters
    start="2026-12-01", end="2026-12-19", interval="1d",
    provider_id="",               # pin a provider ("" = auto-select)
    force=False,                  # ignore freshness gate
    use_cache=True,
    max_retries=2,
)
```

`RequestOutcome` fields: `status, provider_id, records, stored,
duplicates, quality, provenance, error, error_code, attempts,
from_cache, latency_ms` + `as_dict()`.

`JobReport`: `job_id (job-{correlation}), correlation_id,
idempotency_key, status, outcomes, started_at, finished_at,
counts (total/completed/failed/cached/records/stored), as_dict()`.

## Job status rules

| Condition | Status |
|-----------|--------|
| all outcomes completed (incl. dedup/cache) | `COMPLETED` |
| ≥1 completed and ≥1 failed/cancelled | `PARTIAL` |
| none completed, none cancelled | `FAILED` |
| all cancelled | `CANCELLED` |

**Failure isolation**: a failing provider becomes one FAILED outcome;
sibling outcomes and their stored data are untouched. Partial results
are reported, never discarded.

## Retries

* Per-request `max_retries` (default 2) on transient classes only:
  `PROVIDER_TIMEOUT / TRANSPORT / HTTP / CALL_FAILED` + rate limits.
* Rate-limit retries honor `retry_after`; others use exponential
  backoff with jitter-free deterministic delays (tests stay fast).
* Job `deadline = start + timeout_seconds` caps every wait.

## Cancellation & emergency stop

* `engine.cancel()` → cooperative: pending outcomes
  `CANCELLED/ACQUISITION_CANCELLED`; `reset_cancel()` re-arms.
* Limiter emergency stop → current request fails with
  `EMERGENCY_STOP`, remaining requests fail fast (no new work).

## Dedup & idempotency

* **In-job dedup**: identical `dedup_key` (category|instrument|
  dates|interval|query) executes once; later duplicates report
  `duplicates=1` with an explanatory note.
* **Idempotency key**: a completed job with the same key returns a
  replayed report (`replayed_counts`) **without touching providers**;
  `run(force=True)` bypasses.

## Correlation IDs

Every job gets `correlation_id` (caller-supplied or generated). It
flows into: all emitted events, outcome error contexts, store job
history (`acquisition.store.job_history()`), and provenance audit
calls. Logs/events never carry full sensitive payloads.

## Events emitted

| Topic | When | Payload highlights |
|-------|------|--------------------|
| `acquisition.started` | job begin | job_id, correlation_id, requests |
| `acquisition.completed` / `acquisition.partial` / `acquisition.failed` | job end | counts, status |
| `data.updated` | per successful request | category, instrument_id, provider_id, records, stored |
| `data.quality_warning` | STALE/PARTIALLY_VALIDATED/INCOMPLETE | status, issues[:3] |
| `data.conflict_detected` | same-slot disagreement | instrument_id, spread, all values |
| `provider.status_changed` | status transitions | provider_id, status, reason |
| `data.became_stale` | freshness hook | freshness_key |

Event handlers are isolated: a raising subscriber cannot break the
pipeline (test-enforced).
