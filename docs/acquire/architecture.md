# Architecture

## Package layout

```
omar_acquire/
├── module.py          DataAcquisitionModule (CoreEngine integration)
├── orchestration.py   14-stage pipeline, jobs, retries, events
├── instruments.py     universal instrument model + registry
├── normalization.py   central normalization engine
├── quality.py         data quality engine + cross-source compare
├── freshness.py       per-category freshness policies/tracker
├── ratelimit.py       multi-provider limiter + quotas
├── provenance.py      thin adapter over omar_data ProvenanceStore
├── store.py           AcquisitionStore (5 schemas over omar_data)
├── observability.py   AcquireMonitor (metrics/dashboard)
├── security.py        CredentialLoader, header redaction, guards
├── http.py            SafeHttpClient, transports, URL validation
├── models.py          typed models (Quote, OHLCVBar, …)
├── types.py           enums, RateLimitSpec, SourceMeta, RawRecord
├── errors.py          typed error hierarchy (AcquireError base)
└── providers/
    ├── base.py        DataProvider ABC + metadata/capabilities
    ├── registry.py    discovery, status ranking, listeners
    ├── factory.py     create-by-id + builder registration
    ├── mock.py        deterministic offline test doubles
    ├── frankfurter.py FX reference rates (keyless)
    ├── coingecko.py   crypto markets (optional demo key)
    ├── worldbank.py   macro indicators (keyless)
    ├── sec_edgar.py   filings + XBRL statements (declared UA)
    ├── ecb.py         ECB SDMX-JSON reference rates (keyless)
    └── rss_news.py    official publisher RSS/Atom feeds
```

## Module wiring

```
CoreEngine
├── data.infrastructure   (Phase 1.3: DatabaseEngine, RepositoryFactory,
│                          ProvenanceStore, DataCache)
└── data.acquisition      (Phase 1.4)
     services: acquisition.engine | registry | factory |
               instruments | monitor | freshness | limiter |
               store | provenance
     events:   acquisition.* | provider.status_changed | data.*
```

The acquisition module resolves `data.repository` and `data.provenance`
from the CoreEngine at initialize time. If the data module is absent,
startup fails with `ACQUISITION_DEPENDENCY` (or `require_data: false`
for in-memory experiments). **No second storage, cache or provenance
implementation exists in this package.**

## The 14-stage pipeline

| # | Stage | Owner | Failure behaviour |
|---|-------|-------|-------------------|
| 1 | Request creation | `AcquisitionRequest` | validation error → FAILED outcome |
| 2 | Provider selection | `ProviderRegistry.select` | no usable provider → `PROVIDER_NOT_FOUND` |
| 3 | Capability validation | `ProviderCapabilities.serves` | `PROVIDER_CAPABILITY` |
| 4 | Request validation | `_validate_request` | missing instrument/indicator, bad dates |
| 5 | Rate-limit gate | `RateLimiter.acquire` | throttle/quota → retry or `PROVIDER_RATE_LIMIT` |
| 6 | Acquisition | provider method | retries with backoff, then typed error |
| 7 | Raw validation | `classify_http_status` + shape checks | typed HTTP/protocol errors |
| 8 | Normalization | `Normalizer` (non-strict) | invalid records skipped + counted |
| 9 | Quality | `QualityEngine.assess` | STALE/INCOMPLETE/… recorded per record |
| 10 | Provenance | `ProvenanceAttacher` | failure never destroys stored data |
| 11 | Dedup/conflict | content hash + `compare_sources` | conflicts preserved & emitted |
| 12 | Persistence | `AcquisitionStore` | idempotent upserts |
| 13 | Events | `ModuleContext.emit` | handlers isolated (errors swallowed) |
| 14 | Reporting | `JobReport.as_dict` | always produced |

Per-request **failure isolation**: one provider's failure becomes a
FAILED outcome inside a PARTIAL job — other outcomes keep their data.
Batch jobs support a deadline (`timeout_seconds`), cooperative
cancellation, an in-job dedup pass and an idempotency key.

## Data flow (one quote)

```
AcquisitionRequest
  → select provider (capability + availability)
  → limiter.acquire(provider_id) + slot
  → provider.get_quotes(...)  → ProviderResult(records, source)
  → normalize_quote → record {price, ts, currency, latency, raw}
  → quality.assess → status VALIDATED/…
  → provenance.attach → version 1 (omar_data history)
  → store.save_record / upsert_price (content-hash idempotent)
  → cache.put (namespace "acquisition", per-category TTL)
  → freshness.record_success + arm_refresh_gap
  → emit data.updated / acquisition.completed
  → RequestOutcome + JobReport
```

## Threading & determinism

- Registries, limiter, freshness, monitor: `RLock`-protected.
- Events run through the core bus; handler exceptions are isolated.
- Tests use `MockTransport` + fixtures — zero network, deterministic
  mock providers (seeded).
