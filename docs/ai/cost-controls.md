# Cost Controls & Budget Intelligence

`omar_ai.cost.BudgetController` enforces the spending policy for the
AI subsystem. The mission budget is **$600** with conservative
defaults — and the code never pretends to know the provider's real
balance.

## Defaults (`BudgetConfig`)

| Setting | Default | Meaning |
|---|---|---|
| `global_limit_usd` | **600.0** | mission ceiling (hard) |
| `daily_limit_usd` | 20.0 | conservative daily pace |
| `daily_request_limit` | 500 | requests per UTC day |
| `max_cost_per_request_usd` | 1.0 | per-request estimate cap |
| `alert_thresholds` | 0.5, 0.8, 0.95 | fraction-of-limit alerts |
| `block_on_unpriced` | false | unpriced → warn + count (never $0-silent) |

```json
{"modules": {"ai.intelligence": {"budget": {
  "global_limit_usd": 600.0, "daily_limit_usd": 20.0
}}}
```

## Deny-first pre-checks

`enforce_precheck()` runs **before routing** (stop/limits) and
**again per provider attempt** with the cost estimate (per-request
cap + projection). Order: emergency stop → global → daily → request
count → per-request cap → projected global → projected daily.
Failures raise typed errors: `BudgetStoppedError`,
`RequestLimitError`, `BudgetExceededError`.

Budget errors are never confused with provider failures (they are
raised outside the retry/fallback path).

## Recording & auto-stop

`record(model, usage, cost, request_id)` runs after each successful
call — **before** any structured-repair pass, so repairs are subject
to the live budget too (a repair can never bypass a spent limit):

* priced spend accumulates globally and per UTC day;
* crossing a limit post-hoc engages the hard stop
  (`ai.budget.exhausted` event) — defence in depth for costs that
  arrive higher than estimates;
* threshold crossings fire `ai.budget.alert` exactly once per
  (scope, threshold);
* unpriced requests increment `unpriced_requests` — they are counted,
  never silently treated as free.

## Estimates vs actuals

* `CostEstimate(usd, priced, usage, price_card_known, note)` —
  `usd=None` means *unknown*; nothing is invented.
* Prices come from provider metadata (Astra: $10/$50/$1 per MTok,
  preloaded as `ASTRA_PRICES`) or explicit `set_price()`.
* Token usage is `ACTUAL` only when the provider reports it;
  otherwise `ESTIMATED` and flagged as a warning on the result.

## Controls

```python
budget.emergency_stop("anomaly detected")   # audited stop
budget.reset(reason="reviewed")             # explicit recovery
budget.stopped / budget.stop_reason
budget.snapshot()                           # spend, limits, alerts, forecast
budget.forecast()                           # linear projection of LOCAL spend
budget.daily_series()
```

## Honesty guarantees (tested)

* `snapshot()["provider_balance_known"]` is **always `False`** with
  the note that remaining account balance is not available.
* `provider_balance_known` property returns `False` unconditionally.
* Forecasts project **our tracked local spend only** ("provider
  balance not known" in the note) — they never claim a remaining
  balance and never treat $600 as a confirmed current balance.
* No billing API is integrated; actual recording happens only from
  usage/cost data the provider itself reports.

## Cache-aware savings

Cache hits cost nothing: they skip budget pre-checks, record zero
spend, and emit `cached: true` on completion (verified by
`test_cache_hit_costs_nothing`).
