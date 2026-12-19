# Providers

## The DataProvider contract

```python
class DataProvider(ProviderLifecycle, abc.ABC):
    metadata: ProviderMetadata          # class attribute, required

    def get_quotes(instruments) -> ProviderResult
    def get_ohlcv(instrument, *, start, end, interval) -> ProviderResult
    def get_close_series(instrument, *, start, end) -> ProviderResult
    def get_company_profile(instrument) -> ProviderResult
    def get_financial_statements(instrument) -> ProviderResult
    def get_news(query) -> ProviderResult
    def get_macro_series(indicator, *, geography, start, end) -> ProviderResult
    def get_economic_calendar(*, start, end, geography="") -> ProviderResult
    def get_filings(instrument) -> ProviderResult
    def get_shariah_inputs(instrument) -> ProviderResult
```

Every method returns `ProviderResult(records: tuple[RawRecord, ...],
source: SourceMeta)`. Unsupported capabilities raise
`ProviderCapabilityError` — the engine gates by
`metadata.capabilities.serves(category=, asset_class=)` **before**
calling.

`ProviderMetadata` carries: id, name, version, capabilities,
`auth` (`NONE`/`ENV_KEY` + `auth_env_var`), `rate_limit` (a
`RateLimitSpec` whose `documented` flag is **only True when the
provider's official docs publish numbers**), licensing, limitations,
and a `VerificationInfo(docs_url, docs_verified_on, live_verified,
live_note)`.

## Status ladder (honest by construction)

```
UNVERIFIED ──▶ IMPLEMENTED ──▶ CONFIGURED ──▶ CONNECTED ──▶ OPERATIONAL
 adapter exists   config ok      first success    observed success
                                              DEGRADED / UNAVAILABLE
                                              (consecutive failures)
```

* Module start: every provider is `IMPLEMENTED` (or `UNVERIFIED`
  after `mark_unverified`). **Zero HTTP calls happen at startup.**
* `record_success()` → `OPERATIONAL`; `record_failure()` → `DEGRADED`
  (≥5 consecutive → `UNAVAILABLE`).
* `mark_unverified(note)` is sticky: simulated success cannot erase
  a "live test pending" note.
* `availability()` additionally requires credentials for `ENV_KEY`
  providers — a keyless adapter without its key is never *usable*.

## Discovery

```python
registry.discover(category=DataCategory.MARKET_DATA,
                  asset_class=AssetClass.EQUITY,
                  usable_only=True)      # → ranked list
registry.select(category=..., asset_class=...)  # best usable or None
registry.status_report()                 # full dashboard rows
registry.on_status_change(listener)      # (provider_id, status)
```

Ranking uses `status_rank()` (OPERATIONAL=0 … UNAVAILABLE=6), then
documented rate limits.

## Built-in connectors (implemented, offline-tested)

| id | Categories | Auth | Latency | Endpoint (verified from official docs) |
|----|-----------|------|---------|----------------------------------------|
| `frankfurter` | market_data, macro (FX) | none | EOD/delayed | `api.frankfurter.dev/v2/rates` |
| `coingecko` | market_data (crypto) | optional `COINGECKO_API_KEY` | delayed | `api.coingecko.com/api/v3/` |
| `worldbank` | macro, calendar | none | EOD (publication lags) | `api.worldbank.org/v2/country/{cc}/indicator/{code}` |
| `sec_edgar` | filings, fundamentals | declared `SEC_EDGAR_USER_AGENT` | as filed | `data.sec.gov/submissions/…`, `/api/xbrl/companyfacts/…` |
| `ecb` | market_data (FX) | none | EOD reference rates | `data-api.ecb.europa.eu/service/data/EXR/…?format=jsondata` |
| `rss_news` | news | none | delayed feed polling | official publisher RSS/Atom (MarketWatch default feed) |
| `mock`, `mock-failing`, `mock-throttled` | all (fixtures) | none | n/a | offline test doubles, never enabled by default |

Docs verified 2026-12-19; ECB and MarketWatch response shapes were
probed live through the platform fetch tool. **Engine-side egress to
financial APIs is blocked in this sandbox, so `live_verified` notes
always disclose that the full client path is untested here.**

## Documented rejections (never implemented)

| id | reason |
|----|--------|
| `stooq` | ToS restricts to personal use, no redistribution; scripted CSV access reported refused (CAPTCHA/proof-of-work) — bypassing access restrictions is forbidden |
| `yahoo_finance` | no official public API; programmatic access violates ToS (scraping) |
| `fred` | requires account-issued API key (registration) — future optional integration only |
| `alpha_vantage`, `twelve_data`, `newsapi` | require API-key registration — not implemented |

## Adding a provider (no core rewrite)

```python
class MyProvider(DataProvider):
    metadata = ProviderMetadata(
        provider_id="my_source", name="My Source",
        capabilities=ProviderCapabilities(
            asset_classes=frozenset({AssetClass.EQUITY}),
            data_categories=frozenset({DataCategory.MARKET_DATA}),
        ),
        auth=AuthRequirement.NONE,
        rate_limit=RateLimitSpec(documented=False),  # no invented caps
        verification=VerificationInfo(
            docs_url="…", docs_verified_on="2026-12-19"),
    )
    def get_quotes(self, instruments): ...

registry.register(MyProvider())
# or ProviderFactory.register_builder("my_source", builder)
```

`REJECTED_PROVIDERS` and the module's `PROVIDER_SPECS` tuple are the
only places that change for built-ins.
