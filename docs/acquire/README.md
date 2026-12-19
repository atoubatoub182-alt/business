# Data Acquisition Engine — Documentation (Phase 1.4)

The `omar_acquire` package: a real, integrated acquisition engine on
top of Phases 1.1 (core), 1.2 (AI cache/budget patterns) and 1.3
(data infrastructure). Provider discovery, a universal instrument
model, normalization, data quality, freshness, rate limiting,
provenance-backed persistence and 14-stage orchestration — with
**honest status reporting**: an adapter class never counts as
"operational".

## Guides

| # | Guide | Covers |
|---|-------|--------|
| 1 | [Architecture](architecture.md) | Package layout, module wiring, the 14-stage pipeline |
| 2 | [Providers](providers.md) | DataProvider ABC, registry, factory, status ladder, implemented vs rejected |
| 3 | [Instruments](instruments.md) | Universal instrument model, canonical IDs, collisions, aliases |
| 4 | [Normalization](normalization.md) | Types, decimals, currency, timezone, units, field maps, invalid-data rules |
| 5 | [Data quality](quality.md) | Quality statuses, checks, cross-source comparison, shared upstream |
| 6 | [Freshness](freshness.md) | Per-category policies, stale detection, conditional/incremental refresh |
| 7 | [Rate limits](rate-limits.md) | Throttling, quotas, concurrency, Retry-After, emergency stop |
| 8 | [Orchestration](orchestration.md) | Jobs, retries, timeout, cancellation, idempotency, correlation IDs |
| 9 | [Provenance](provenance.md) | omar_data ProvenanceStore adapter, versions, lineage, audit |
| 10 | [Storage & cache](storage-cache.md) | AcquisitionStore schemas, idempotent upserts, unified cache policies |
| 11 | [Security](security.md) | SSRF/URL policy, secrets, redaction, untrusted provider content |
| 12 | [Observability](observability.md) | Metrics, provider dashboard, job history, event topics |
| 13 | [CoreEngine integration](integration.md) | Module lifecycle, services, configuration reference |
| 14 | [Testing](testing.md) | 31 offline test groups, mocks, recorded fixtures, live gating |
| 15 | [Performance](performance.md) | Measured batch/concurrency numbers with environment |
| 16 | [Limitations & honest availability](limitations.md) | Unimplemented items, provider rejections, live status |

Runnable examples: [`examples.py`](examples.py) — verified to execute
(`python3 docs/acquire/examples.py` → ALL EXAMPLES OK).

## Quickstart

```python
from omar_core import CoreEngine
from omar_data import DataInfrastructureModule
from omar_acquire import DataAcquisitionModule, AcquisitionRequest
from omar_acquire.types import DataCategory

engine = CoreEngine({"modules": {
    "data.infrastructure": {},
    "data.acquisition": {"providers": {"mock": {}}},
}})
engine.register_module(DataInfrastructureModule())
engine.register_module(DataAcquisitionModule())
engine.start()

acq = engine.get_service("acquisition.engine")
inst = engine.get_service("acquisition.instruments").resolve(
    "AAPL", exchange="NASDAQ"
)
report = acq.run([AcquisitionRequest(
    category=DataCategory.MARKET_DATA, instrument=inst,
)])
print(report.status, report.counts)
engine.stop()
```

Run the executable tour: `python3 docs/acquire/examples.py`.

## Design rules carried into every guide

1. **Never claim operational because an adapter exists** — status
   advances only through observed success.
2. **Never assume a ticker is globally unique.**
3. **Missing ≠ 0**; invalid data is reported, never silently fixed.
4. **Delayed is never labeled real-time.**
5. **Repetition across providers sharing one upstream source is not
   verification** — competing values are preserved.
6. **No invented endpoints, credentials, or rate-limit numbers.**
7. **Storage/provenance/cache come from `omar_data`** — no duplicates.
