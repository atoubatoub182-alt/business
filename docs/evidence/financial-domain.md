# Financial-Domain Validators

Six pluggable validators (`DomainValidatorRegistry`) — each knows its
evidence types, sanity checks, and comparability rules. New domains
`register()` a validator; nothing becomes one giant conditional.

| Validator | Evidence types | Key checks |
|-----------|----------------|------------|
| `MarketDataValidator` | market_observation | `ts`, instrument identity, currency, latency label ∈ {real_time, delayed, eod…}, boolean `adjusted` |
| `FundamentalsValidator` | financial_statement, company_disclosure | reporting period, currency, decimal value; **zero without `explicit_zero` → error** (missing ≠ 0) |
| `MacroValidator` | economic_indicator, central_bank_publication | indicator id, region, observation period; null observation warns (never zero-filled) |
| `DisclosureValidator` | regulatory_filing, official_announcement | filing id, issuer, amended-filing → original reference |
| `NewsValidator` | news_metadata | headline, `published_at`, **`full_text` present → error** (copyright: metadata/links/excerpts only) |
| `ShariahValidator` | derived_calculation, research_report | screening results require `methodology` + `methodology_version` + `basis`; raw financial figures stay raw; null financials warn — a screening calculation is never stored as a ruling |

## Comparability contract

`validator.comparability(a, b)`:

1. identity fields (instrument, metric, indicator, issuer, region,
   interval, adjustment, seasonal adjustment, scale…) must match;
2. currency and units must match when both present;
3. period keys must match (period-specific validators);
4. domain-specific bases (accounting basis, screening methodology)
   must match; unknown basis → `UNKNOWN` (no conflict possible);
5. identical observation slot (`fingerprint` / canonical URL /
   headline) → comparable duplicate.

`UNKNOWN` and `NOT_COMPARABLE` both **block** conflict creation —
only `COMPARABLE` pairs with differing values/statements open a
`ConflictRecord`.

`validate(record)` returns issue dicts `{code, message, severity}`
(`error` | `warning`) used in tests and available for assessment
uncertainty notes.
