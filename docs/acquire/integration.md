# CoreEngine Integration

## Registration

```python
from omar_core import CoreEngine
from omar_data import DataInfrastructureModule
from omar_acquire import DataAcquisitionModule

engine = CoreEngine(config)
engine.register_module(DataInfrastructureModule())   # first: storage
engine.register_module(DataAcquisitionModule())
report = engine.start()      # plan orders data.infrastructure first
```

Module metadata: `id="data.acquisition"`, `version="1.4.0"`,
dependencies `events/config` (optional) + `data.infrastructure`
(module, optional-but-required-unless-`require_data:false`),
capabilities `acquisition.providers:discover`, `acquisition.pipeline:run`,
`acquisition.instruments:registry`, `acquisition.freshness:track`,
`acquisition.quality:assess`, `acquisition.ratelimit:enforce`,
`acquisition.jobs:history`.

## Lifecycle hooks

| Hook | Behaviour |
|------|-----------|
| `initialize(context)` | resolve data services, build providers/limiter/freshness/store/engine, register `acquisition.*` services; re-entrant across restarts |
| `activate()` | seed `provider.status_changed` events (statuses stay IMPLEMENTED/UNVERIFIED — **no network**) |
| `suspend/resume` | events only |
| `shutdown(reason)` | cancel engine, emit stopped |
| `health()` | FAILED/STOPPED/OK + honest details |

## Services

| Name | Interface |
|------|-----------|
| `acquisition.engine` | `AcquisitionEngine` (run, cancel, job_history) |
| `acquisition.registry` | `ProviderRegistry` |
| `acquisition.factory` | `ProviderFactory` |
| `acquisition.instruments` | `InstrumentRegistry` |
| `acquisition.monitor` | `AcquireMonitor` |
| `acquisition.freshness` | `FreshnessTracker` |
| `acquisition.limiter` | `RateLimiter` |
| `acquisition.store` | `AcquisitionStore` |
| `acquisition.provenance` | `ProvenanceAttacher` |

Ownership is enforced: acquisition services are registered under
owner `data.acquisition`; data-module services stay untouched.

## Configuration reference (`modules["data.acquisition"]`)

```json
{
  "providers": {
    "mock": {},
    "coingecko": {"api_key_env": "COINGECKO_API_KEY"},
    "sec_edgar": {"enabled": true},
    "frankfurter": {"rate_limit": {"requests": 10, "per_seconds": 1.0}}
  },
  "instruments": [
    {"symbol": "AAPL", "asset_class": "equity", "exchange": "NASDAQ",
     "quote_currency": "USD"},
    {"symbol": "BTC", "asset_class": "crypto",
     "provider_symbols": {"coingecko": "bitcoin"}}
  ],
  "freshness_thresholds": {"market_data": 900},
  "rate_limit": {"requests": 1000, "per_seconds": 1.0,
                 "daily_limit": 10000, "concurrency": 8},
  "http_timeout": 8.0,
  "max_response_bytes": 5000000,
  "news_feeds": ["https://…/feed.xml"],
  "require_data": true
}
```

* `providers.<id>` present ⇒ provider built with that config
  (absent + `default_enabled=False` ⇒ local test doubles skipped).
* Secrets only via `api_key_env` names — never inline values.
* `require_data: false` allows engine-less experiments (no store/
  provenance; pipeline reports that honestly).

## Convenience API

```python
acq = engine.get_service("acquisition.engine")
report = acq.run([AcquisitionRequest(...)], correlation_id="…",
                 idempotency_key="…", timeout_seconds=30)
# module-level sugar:
mod = ...  # DataAcquisitionModule instance
mod.acquire({"category": "market_data", "instrument_id": "…" })
mod.status_report(); mod.metrics(); mod.register_instrument(inst)
```
