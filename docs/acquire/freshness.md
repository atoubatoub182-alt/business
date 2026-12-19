# Freshness Policies

Per-category staleness rules with conditional and incremental refresh.
Implemented by `FreshnessTracker` + `FreshnessPolicy`.

## Policies

| Category | Default max age | Refresh gap | Notes |
|----------|-----------------|-------------|-------|
| market_data | 30 min | policy gap | quotes/OHLCV move intraday |
| news | 15 min | policy gap | feeds poll courteously |
| calendar | 2 h | policy gap | schedules change slowly |
| macro | 3 h | policy gap | publication lags anyway |
| filings | 3 h | policy gap | EDGAR adds continuously |
| fundamentals | 12 h | policy gap | statements change quarterly |
| shariah | 24 h | policy gap | slow-moving attributes |

Overrides via config:

```json
{"data.acquisition": {"freshness_thresholds": {"market_data": 900}}}
```

`FreshnessPolicy.for_category(cat, overrides)` also accepts
`refresh_gap_seconds`, `supports_incremental`, `expire_after_seconds`.

## State machine (per freshness key `"{category}:{subject}"`)

```python
tracker.record_attempt(key, status="error", error="…")
tracker.record_success(key, newest_record_ts=epoch)
tracker.arm_refresh_gap(key, category=…)   # cooldown after an attempt
tracker.mark_stale(key)
tracker.is_stale(key, category=…)
tracker.should_refresh(key, category=…, force=False)
tracker.next_eligible(key, category=…)
tracker.stale_keys()                       # → [(key, category), …]
```

`should_refresh` is the **conditional-refresh gate** the pipeline runs
before any network call:

1. `force=True` → always fetch;
2. no prior success → fetch;
3. age ≤ max_age → **skip** (serve cache);
4. inside the refresh gap → **skip** (no unbounded polling);
5. otherwise → fetch.

The refresh gap after every attempt (success or failure) is what
prevents tight retry loops against a struggling provider.

## Pipeline integration

* After a successful acquisition: `record_success` + `arm_refresh_gap`
  + persistence via `AcquisitionStore.save_freshness`.
* After a failed acquisition: `record_attempt(status="error")` +
  gap + persistence.
* On module start: `engine.load_freshness()` restores persisted state
  so restarts do not reset the world.
* Stale-key count surfaces in `ModuleHealth.details["freshness_stale_keys"]`
  and monitor `freshness.stale_keys`.
* Quality records are marked `STALE` when assessed against a key whose
  last success is older than the policy (first-ever fetch exempt —
  new data is not stale data).

## Persistence round-trip

`FreshnessState.as_dict()` → `store.save_freshness(key, dict)` →
`store.load_freshness()` → restored into the tracker. Fields:
`last_success_at, last_attempt_at, last_status, last_error,
next_eligible_at, last_record_ts`.
