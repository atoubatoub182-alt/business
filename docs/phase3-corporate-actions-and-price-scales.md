# Corporate-action and price-scale audit — PARTIAL

## Temporal contract and strict gate

Knowledge time (when information became available) is distinct from economic
effective time (when an action changes an instrument or position). The current
`CorporateAction` has `ex_date`, `created_at` (database ingestion time),
source/provider and terms. It has no announcement/publication or availability
time, revision identity/history, record date, payment date, confirmation state,
or market-session calendar. Ingestion time is not a substitute for publication
or availability. The existing evidence temporal services do not reconstruct the
market action table's revisions for a backtest.

`BacktestConfig(require_point_in_time=True)` refuses before data retrieval or
snapshot creation. Experiment `sim_config` forwards this boolean and rejects
non-booleans. No strict historical result is produced; this is a guard, not a
point-in-time implementation. The default legacy research mode remains available
for compatibility and is **not temporally sound or suitable for reliable
performance claims**. Strict experiment reproduction remains blocked.

## Known price and action defects

The market `Bar` carries currency, provider, source, timestamps and flags, but
no authoritative adjustment-state, instrument multiplier or volume-convention
metadata. Absence of an adjustment flag does not prove raw prices. The legacy
backtest calls split back-adjustment through the evaluation end for execution
bars, while feature rows are fetched separately as raw market bars. A later
within-window split can affect earlier execution prices, with inconsistent
price scales between decisions and execution. Bounds at the backtest end do
not fix within-window look-ahead. The legacy feature pipeline can incorporate
corrected bars without proving when they were available.

`CorporateActionService.adjust_prices` now refuses bars explicitly marked
`split_adjusted` and bars belonging to a different instrument. This catches
some duplicate adjustments but **cannot** identify unmarked adjusted bars,
dividend-adjusted/total-return series or mixed price/volume conventions. No FX,
benchmark, units or full adjustment compatibility validation is established.
Unsupported delistings, mergers, spin-offs, rights and other action types now
raise when encountered by the backtest rather than being labeled a split.
Cash dividends and split actions in the legacy backtest are still not
point-in-time safe; no correction/revision resolution is implemented.

## Standalone portfolio ledger checks

`Portfolio.apply_split` uses ratio new shares / old shares; it rounds quantity
and average price separately to eight decimal places using the active Decimal
context rounding mode (normally half-even). The product can therefore differ
slightly from the pre-split basis. Fractional simulated shares are retained;
no exchange lot rounding, fractional entitlement or cash-in-lieu is modeled.
Splits resulting in a quantity that rounds to zero are rejected. No action-ID
idempotency or durable transaction isolation is claimed.

`apply_dividend` immediately credits current shares times the supplied amount,
rounded to eight decimal places. This is a simplified ledger operation, **not**
a verified entitlement, receivable, ex-date/payment-date, withholding, dividend
reinvestment or multi-currency model. Dividend amounts and split ratios must be
finite and non-negative/positive respectively. The chronological ledger
reconciliation now replays split quantity transformations, checks recorded
split quantities and matches fills to fill events. It is not an independent
cash-ledger audit and cannot establish economic correctness on its own.

`tests/test_phase3_corporate_action_safety.py` independently checks numeric
split/dividend/sale sequences, reverse splits, fractions, ledger tampering,
invalid actions, duplicate marked adjustment and strict rejection. It does not
verify historical corporate-action knowledge states, real exchange practices or
replay of revisions. The observed-input manifest records explicit incomplete
methodology descriptors and remains incomplete; it is not an immutable
point-in-time snapshot.
