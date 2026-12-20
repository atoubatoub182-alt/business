# Experimental revision-aware raw-price research — PARTIAL

`BacktestConfig(corporate_action_method="revision_raw_research",
price_convention="caller_asserted_raw_ohlcv")` opts into an experimental
simulation path. The default legacy path is unchanged. `require_point_in_time`
continues to reject **all** runs: this experiment is not a strict or certified
historical methodology. This mode always returns backtest status `unevaluable`;
its calculations must not be represented as verified historical performance.

## Data and chronology

The path fetches one daily USD instrument's bars once. The same bar objects are
passed to `FeatureService.rows_from_bars` and used for execution/valuation;
the feature method intentionally bypasses the existing cache. Features use
unadjusted input values and are **not** split-normalized, so rolling windows
crossing splits contain a raw discontinuity. Known adjusted flags are rejected,
but there is no authoritative adjustment-state metadata: the raw convention is
only the caller's assertion. OHLCV availability, original versions, market
calendar and instrument identity history remain unverified. Benchmarks,
multi-instrument runs, non-USD bars and same-bar fills are rejected in this
mode. It is limited to 5,000 timeline events, 5,000 bars and 100 visible action
revisions per timestamp and 20,000 selected-revision trace entries.

At each decision bar the existing `market.actions.revisions_as_of` API supplies
source-specific revisions known by source availability **and** local ingestion.
Knowledge of a future effective action is recorded but does not change positions
or earlier prices. An eligible split/reverse split changes the portfolio at the
first bar at or after its effective time, using the existing split ledger.
Different revisions for an already applied event, ambiguous same-type actions
at the same effective time, actions learned after their effective time, and
pending orders crossing a split cause an error. Actions effective before the
simulation start are recorded as excluded, since the simulated portfolio starts
without positions. No automatic source ranking or merging is performed.

Cash dividends are rejected: the revision schema lacks payment-date and
receivable terms. Stock dividends, conversions, mergers and delistings remain
unsupported. No fallback to the legacy action table occurs. An empty revision
query does **not** prove absence of an action. Historical corrections to bars,
actions learned after the evaluation end, corporate-action completeness,
fractional-share and cost-basis rounding, warm-up split effects, and market
sessions are not certified. Direct per-bar action queries are not an atomic
snapshot and can be expensive. This mode is not a substitute for the missing
shared, validated as-of data contract.

## Audit and replay

The `observed-inputs-v3-revision-research` manifest contains each decision
bar's selected source-specific revision records and decision status, and hashes
that trace together with configuration, features and raw bars. It marks itself
incomplete. Revision identities are captured but this is **not** an immutable
snapshot; the default reproduction compares observed inputs and results, and
strict complete reproduction remains rejected. The trace excludes revisions
not yet visible and therefore does not establish source completeness.
Optimization does not score backtests whose result status is `unevaluable`.

## Evidence and open work

`tests/test_backtest_revision_raw_research.py` exercises persisted revision
selection, a future split, announcement-before-effective behavior, split
ledger quantity and equity, conflicts, late knowledge, later corrections,
pending orders, feature inputs and experimental manifest/replay. These tests
use deterministic offline fixtures with future-dated synthetic bars so that
local ingestion precedes the simulated decision timestamps. They do not prove
live provider availability or complete historical correctness. Further work:
versioned raw bars and validated price/volume metadata, authoritative
calendars and identity, explicit source completeness/conflict resolution,
correct warm-up analytical treatment, dividend entitlement/payment accounting,
immutable input capture, and independent end-to-end replay and temporal tests.

## Small performance smoke test

Command: `PYTHONPATH=tests:. .venv/bin/python examples/revision_raw_benchmark.py`.
On CPython 3.11.2, Linux 6.1.158+ x86_64/glibc 2.36, processor model not
reported, the 50-bar/one-instrument/one-revision synthetic SQLite fixture ran
once for warm-up and five measured times with persistence. Seconds: 0.008677,
0.009610, 0.008567, 0.008508, 0.008568; mean 0.008786. Memory was not
measured. This is a tiny smoke test of an **unevaluable** path, not a
comparison with the legacy method or an indication of correctness, capacity
or production performance. The fixture uses test helpers and temporary data.
