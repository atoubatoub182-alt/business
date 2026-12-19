# Limitations & Honest Availability

This page separates **architecture readiness** from **live data
availability**, and lists everything not implemented with reasons.

## Verdict summary

| Dimension | State |
|-----------|-------|
| Architecture (pipeline, registry, normalization, quality, freshness, rate limits, provenance, storage, cache, events, security) | **implemented and tested** (404 acquire tests, 31 groups) |
| Provider adapters | **implemented**, offline-tested against recorded fixtures |
| Live provider connectivity from this runtime | **NOT demonstrated** — sandbox egress to financial APIs is blocked (curl → 000 for frankfurter/worldbank/coingecko) |
| Endpoint/response-shape verification | done via platform page-fetch on **2026-12-19** (docs + ECB SDMX + MarketWatch RSS shapes); disclosed in each `VerificationInfo.live_note` |
| Credentials for keyed providers | **not present** — live operation requires user-provided `COINGECKO_API_KEY` / `SEC_EDGAR_USER_AGENT` etc. |

**No provider is reported OPERATIONAL because its adapter exists.**
Status advances only through observed success; at rest every connector
is `IMPLEMENTED`/`CONFIGURED` with `total_requests == 0`
(test-enforced).

## Unimplemented requirements (with reasons)

| Item | Reason |
|------|--------|
| Live end-to-end tests hitting real endpoints | network egress blocked in sandbox; writing green "live" tests without network would be fake — they are omitted, not stubbed |
| Stooq connector | ToS = personal use only, no redistribution; scripted access refused (CAPTCHA/proof-of-work). Bypassing access restrictions forbidden |
| Yahoo Finance connector | no official public API; programmatic access = ToS violation (scraping) |
| FRED / Alpha Vantage / Twelve Data / NewsAPI | require account/API-key registration; not taken on (no purchases, no new accounts). Listed as future optional-key integrations |
| Claimed free-tier numeric limits for CoinGecko etc. | official terms/limits **not verified** — `RateLimitSpec(documented=False)` conservative defaults instead; inventing numbers is forbidden |
| Full copyrighted article bodies | by design: news stores metadata + link + excerpt ≤500 chars only |
| Postgres/Redis acquisition backends | Phase 1.3 interfaces are open for later backends; this phase uses the existing SQLite/filesystem path only (no external services assumed) |
| AI-based classification/routing in acquisition | acquisition must not require AI — keyword classification and deterministic selection only |
| Persisted rate-limit quota usage across restarts | limiter stats are in-memory; job history/freshness/instruments persist (documented scope) |
| Provider health persistence across restarts | health lives in monitor/registry for the running process; not written to store (would need a new table — not claimed as present) |

## Known scope boundaries

* Quotes are persisted in `acq_records`; conflict detection across
  providers currently runs on `acq_prices` (OHLCV slots) — quote-level
  disagreement surfaces via quality/records, not the price-slot
  conflict event.
* `status_report().status` is the conservative *availability* view
  (degrades at ≥3 consecutive failures); `health.status` reflects
  observed success/failure immediately. Both rows are shown — no
  single number hides the other.
* Freshness thresholds are engineering defaults per category, tuned
  from data cadence (EOD/intraday/publication lag) — not provider
  SLAs.

## Reproducing the evidence

```bash
python3 -m pytest tests/ -o addopts=""            # 1627 green (1223+404)
python3 -m pytest tests/test_acquire_*.py -o addopts="" -s   # ACQ_PERF lines
python3 docs/acquire/examples.py                  # ALL EXAMPLES OK
```
