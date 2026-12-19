# Universal Instrument Model

**A ticker is never assumed globally unique.** Identity is the
canonical instrument ID; symbols are resolution keys with explicit
disambiguation.

## Canonical ID

```
{asset_class}:{exchange}:{symbol}      # e.g. equity:NASDAQ:AAPL
{asset_class}::{symbol}                # exchange-less: crypto::BTC
```

Symbol and exchange are validated (`validate_symbol`,
`validate_exchange`) and upper-cased in the ID. Asset classes:
`equity, etf, index, crypto, fx, commodity, future, bond, other`.

## Instrument record

```python
Instrument(
  instrument_id, symbol, asset_class,
  exchange, market, name,
  quote_currency, base_currency,          # FX pairs keep both
  provider_symbols={"coingecko": "bitcoin", "sec_edgar": "0000320193"},
  aliases=("XBT",),                       # alternative resolution keys
  metadata={"cik": "0000320193", ...},    # provider-specific extras
)
```

`instrument.provider_symbol("coingecko")` returns the provider-native
slug — connectors never reinterpret the canonical symbol.

## Registry rules

| Operation | Behaviour |
|-----------|-----------|
| `register` identical content | idempotent (returns existing) |
| `register` same ID, different content | `RequestValidationError` — caller bug, never silently merged |
| `resolve(symbol)` unique | returns the instrument |
| `resolve(symbol)` ambiguous | `InstrumentAmbiguityError` listing **all candidates** — never auto-picks |
| `resolve(symbol, exchange=…)` / `asset_class=…` | disambiguates explicitly |
| `resolve(unknown)` | `InstrumentNotFoundError` |
| alias hit (`XBT`) | resolves to the canonical record |
| `collisions()` | symbol-only overlaps surfaced for review |

`AAPL` on NASDAQ and LSE are two instruments; a bare `resolve("AAPL")`
raises with both IDs in the error context. Same for `ABC` across four
exchanges — the test suite proves this survives restarts.

## Persistence

`AcquisitionStore.save_instrument/load_instruments` round-trip
`as_dict()` payloads under namespace `acquisition`. On module start:

1. config `instruments:` entries register first (user intent wins);
2. persisted rows load only for IDs not already present;
3. conflicts raise rather than overwrite.

Re-registration of identical content after restart is a no-op
(dedup by `instrument_id`).

## Export / import

```python
rows = registry.export()          # list[dict]
registry2.import_dicts(rows)      # rebuilds via Instrument.create
```
