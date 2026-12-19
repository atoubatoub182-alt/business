# Testing

31 test groups in `tests/test_acquire_*.py` — **100% offline**:
deterministic mock providers, recorded HTTP fixtures via
`MockTransport`, local SQLite under `tmp_path`. Test success never
depends on internet access, credentials, or paid services.

## Groups

| # | File | Focus |
|---|------|-------|
| 1 | test_acquire_foundation | errors, enums, content hash, backoff, specs |
| 2 | test_acquire_instruments | canonical IDs, collisions, ambiguity, aliases |
| 3 | test_acquire_normalization | decimals/currency/tz/units/field maps/invalid rules |
| 4 | test_acquire_quality | checks, statuses, mark_verified, compare_sources |
| 5 | test_acquire_freshness | policies, gates, gaps, stale keys |
| 6 | test_acquire_ratelimit | buckets, quotas, concurrency, Retry-After, stop |
| 7 | test_acquire_security | SSRF policy, redaction, credential loader |
| 8 | test_acquire_http | SafeHttpClient, MockTransport, status classification |
| 9 | test_acquire_provider_base | capabilities, availability, status ladder |
| 10 | test_acquire_registry | discovery, ranking, listeners, reports |
| 11 | test_acquire_factory | create-by-id, builders, unknown-id errors |
| 12 | test_acquire_mock_provider | fixtures, failure injection, call recording |
| 13 | test_acquire_frankfurter | recorded fixtures, EOD labeling, keyless |
| 14 | test_acquire_coingecko | markets/chart fixtures, key header, slug mapping |
| 15 | test_acquire_worldbank | aliases, pagination shape, None preserved |
| 16 | test_acquire_sec_edgar | submissions/XBRL fixtures, declared User-Agent |
| 17 | test_acquire_ecb | SDMX-JSON fixtures (production-verified shape) |
| 18 | test_acquire_rss_news | RSS/Atom parse, excerpt-only, classification |
| 19 | test_acquire_store | schemas, idempotent upserts, jobs, persistence |
| 20 | test_acquire_provenance | versions, lineage, which-version-used, audit |
| 21 | test_acquire_observability | counters, percentiles, caps, snapshots |
| 22 | test_acquire_pipeline | 14-stage happy path, gates, batches |
| 23 | test_acquire_failures | isolation, retries, timeout, cancellation, stop |
| 24 | test_acquire_dedup_idempotency | in-job dedup, replay, freshness gate |
| 25 | test_acquire_conflicts | conflict events, competing values, shared upstream |
| 26 | test_acquire_cache | DataCache reuse, namespaces, TTLs |
| 27 | test_acquire_module_lifecycle | services, hooks, health, restart |
| 28 | test_acquire_core_events | acquisition.*/provider.*/data.* topics, isolation |
| 29 | test_acquire_status_honesty | adapter ≠ operational, delayed ≠ realtime, rejections |
| 30 | test_acquire_instruments_persistence | config+persist merge, restart, collisions |
| 31 | test_acquire_performance | batch/concurrency timings, bounded memory |

## Running

```bash
python3 -m pytest tests/ -o addopts=""          # full suite
python3 -m pytest tests/test_acquire_*.py -o addopts=""
python3 docs/acquire/examples.py                # runnable examples
```

(pyproject `addopts = "-q"` suppresses the summary; override with
`-o addopts=""`.)

## Live testing policy

* **No fake live tests.** The sandbox blocks egress to financial
  APIs (documented), so no test pretends a live call succeeded.
* Doc/response-shape verification happened through the platform's
  page-fetch tool on 2026-12-19 (ECB SDMX and MarketWatch RSS
  shapes were probed live); `VerificationInfo.live_note` discloses
  that the engine-side client path remains untested here.
* When run in an environment with network access, live checks belong
  behind explicit opt-in (env var/credentials) — skipped honestly,
  never asserted green by stubs.

## Determinism

* `MockProvider(seed=…)` produces byte-identical fixtures per seed.
* Injected failures: `fail_next(times, error)` (bounded) vs
  `always_fail` (persistent).
* `RateLimitedProvider(throttle_times=n)` simulates 429s.
* Clocks are injectable (`RateLimiter(clock=…)`,
  `FreshnessTracker(clock=…)`) for gap/quota tests.
