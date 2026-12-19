# Normalization Engine

One central engine (`Normalizer`) converts raw provider payloads into
canonical records. Rules: **invalid data is reported, never silently
"fixed"**; **missing stays missing (never 0)**; raw payloads are kept
when permitted.

## Primitive converters

| Function | Rules |
|----------|-------|
| `to_decimal(v, required=…)` | plain/`1,234.56` strings; `None`/`""` → `None` (missing ≠ zero); non-numeric → `NormalizationError` |
| `to_currency(v, required=…)` | ISO codes validated + upper-cased; **unknown code raises** — never invented |
| `to_timestamp(v, …)` | epoch s/ms heuristic (>1e11 ⇒ ms), ISO-8601, date-only, `Z` suffix; naive → UTC (documented assumption); invalid → raises |
| `apply_scale(v, scale)` | explicit scales only (`units/thousands/millions/billions/trillions`); **unknown scale raises** — never guessed |
| `detect_outlier(v, prev, max_relative_change)` | flags jumps for review — **values are never rewritten** |

## Field maps

```python
FieldSpec(target, source_path, kind="raw|decimal|timestamp|currency|scale",
          required=False, default=None)
```

`extract_path(payload, "line_items.revenue")` walks nested dicts;
missing paths yield `None` (which for required fields becomes a
normalization error, not a default).

## Record normalizers

| Method | Key guarantees |
|--------|----------------|
| `normalize_quote` | price/ts required; `currency` optional; `latency` enum preserved (**delayed stays delayed**); `raw` payload kept |
| `normalize_ohlcv` | OHLC invariants checked (`low ≤ open/close ≤ high`) — violation ⇒ report failed, **values untouched**; `adjusted`/`adjustment_note` explicit (unadjusted ⇒ `adjusted=None`, not guessed) |
| `normalize_close_point` | ts + close for series data |
| `normalize_statement` | `line_items` via explicit paths; missing items → `None`; `original_values` keeps as-reported numbers; `scale` recorded; period/fiscal/filing metadata preserved |
| `normalize_news` | headline+published_at+retrieved_at required; non-http URL fails; **excerpt capped (≤1000 chars)** — full articles are never stored; publication-vs-occurrence times both kept (`published_at`, `event_occurred_at`) |
| `normalize_observation` (macro) | `value=None` legitimate for missing observations; release/revision dates preserved separately (revisions are not overwrites) |

## Strict vs pipeline mode

* `Normalizer(strict=True)` (default for direct use): a failed report
  raises `NormalizationError` — callers want exceptions.
* The acquisition pipeline uses `Normalizer(strict=False)`: every
  record produces a `NormalizationReport`; invalid records are
  skipped and counted, valid siblings still land. If **all** records
  fail, the request fails with `NORMALIZATION_FAILED`.

## Timezone policy

All timestamps are normalized to aware UTC datetimes. Naive ISO input
is interpreted as UTC and flagged via `NormalizationReport.tz_assumed_utc`
— never silently localized to machine time.
