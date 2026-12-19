# Storage & Cache

## AcquisitionStore (5 schemas over omar_data)

All tables live in the Phase 1.3 SQLite engine under namespace
`acquisition` (created idempotently via `ensure_schemas()`):

| Table | Purpose | Key columns |
|-------|---------|-------------|
| `acq_prices` | OHLCV bars | instrument_id, interval, ts, OHLCV, provider_id, quality, content_hash |
| `acq_records` | normalized non-price records (news, macro, filings, statements, calendar, shariah, quotes) | category, record_key, entity_id, payload JSON, provider_id, source_ref, quality, content_hash |
| `acq_jobs` | job history | job_id, status, correlation_id, counts JSON, errors JSON, idempotency_key, timestamps |
| `acq_freshness` | freshness states | freshness_key, last_success/attempt, status, next_eligible |
| `acq_instruments` | instrument snapshots | instrument_id, symbol, asset_class, payload JSON |

### Idempotent writes

* `upsert_price(bar)` — identical `content_hash` → no-op (`False`).
  Same provider+slot with different content → **replace** (revision).
  Different provider+slot → **both rows kept** (competing values).
* `save_record(...)` → `(written, content_hash)` — identical content
  for the same `record_key` is a no-op; changed content writes a new
  current row (full history lives in provenance versions).
* `record_job(...)` upserts by `job_id`;
  `find_job_by_idempotency(key)` powers replay.
* `save_instrument` upserts by `namespace|instrument_id`.

### Query helpers

`list_prices(instrument_id, interval, start, end, limit≤1000)` —
date-only `end` is expanded to include the whole day.
`records_by_category`, `find_record`, `job_history`, `load_freshness`,
`load_instruments`.

## Unified cache (reused from Phase 1.3)

The engine resolves `data.cache` (the `DataCache` that itself reuses
the Phase 1.2 AI `ResponseCache`) — **no separate cache system**.

* Namespace: `"acquisition"`.
* Key: the request `dedup_key`.
* Value: JSON-safe list of normalized records.
* Per-category TTLs:

| Category | TTL |
|----------|-----|
| market_data | 5 min |
| news | 5 min |
| filings | 1 h |
| calendar | 1 h |
| macro | 1 h |
| fundamentals | 6 h |
| shariah | 24 h |

### Cache-aware flow

1. Request not forced → freshness gate (`should_refresh`).
2. Fresh → `cache.get(key, namespace="acquisition")` → hit returns
   `from_cache=True` outcomes **without provider or limiter calls**.
3. Miss/stale → full pipeline → `cache.put(..., ttl_seconds=…)`.

Cache hits are counted (`AcquireMonitor.cache.hits/misses/hit_rate`).
Namespace isolation is enforced by `DataCache` (another namespace
cannot read acquisition entries; sensitive namespaces bypass).

## Restart safety

Job history, freshness states and instruments survive restarts;
prices/records are durable in SQLite with WAL. The engine's
`load_freshness()` restores tracker state on module start.
