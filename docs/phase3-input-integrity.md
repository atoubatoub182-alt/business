# Phase 3 observed-input integrity (partial)

A backtest continues to record its decision-window dataset snapshot. Its result also contains `snapshot.input_manifest`, an `observed-inputs-v2` manifest. It hashes ordered raw bars including the loaded warm-up period, computed feature rows, corporate-action records observed at capture time, strategy definition, simulation configuration and feature definitions. The manifest records the feature and software versions and excludes the snapshot ID from the configuration component, because a database pointer is not content.

The digest is computed from compact sorted-key JSON, using exact Python float serialization and decimal strings. Non-finite values are rejected. Timestamps are recorded as supplied by the underlying data contracts; equivalent timestamp spellings are not normalized. This is a versioned **observed input** fingerprint, not a complete or atomic data snapshot. It does not persist all source observations independently of mutable databases and cannot ensure that the bars, feature rows and action records were read atomically. Action records can change between capture and use. Arbitrary external trading-calendar behavior, point-in-time instrument metadata, universe membership, corporate-action announcement time, availability and revisions are not captured or verified. Consequently `complete` is always false and `missing_or_unverified` explains the gaps. A matching fingerprint and output do not establish full reproducibility or temporal correctness.

A reproduction compares the observed-input hash as well as the decision-window snapshot, configuration and equity curve. `full_input_reproducibility_verified` remains false. Historical corrections to the decision-window snapshot are rejected when an existing snapshot is reused. Warm-up mutations change the observed-input fingerprint, but are not rejected before the replay executes and are not part of the decision-window snapshot ID.

Corporate-action price adjustment is restricted to actions no later than the end of the backtest; failures to load or adjust actions are not silently ignored. This does **not** solve look-ahead within the backtest: a split later in the evaluation period may affect earlier adjusted prices. Features use raw prices while execution uses adjusted prices; split accounting and dividend timing are not fully validated. Outputs explicitly warn about these defects and must not be represented as temporally sound or suitable for investment decisions.

The market data contracts do not prove when a bar, corporate action, revision or provider correction became available. They cannot support a claim of strict point-in-time integrity. Missing market availability information is not currently a general fail-closed gate. Fundamental/news/macro feature inputs are not fully integrated into the backtest engine. Refer to `phase3-continuation-matrix.md` for the remaining work.

`ExperimentService.reproduce(id, require_complete=True)` now fails before
creating a replay because complete manifest verification is not implemented.
The default remains an observed-input comparison and must not be interpreted as
a guarantee. Current numerical stress simulations also reject non-finite,
non-positive or otherwise invalid equity inputs, returns below -100%, and
compounding overflow rather than silently emitting meaningless outcomes.

`observed-inputs-v2` adds explicit descriptors for the legacy action, price and
accounting methodology; unavailable currency/unit, identity and calendar
versions remain documented gaps. A v1 fingerprint is not comparable to a v2
fingerprint even with identical bars. A strict point-in-time backtest can be
requested with `require_point_in_time=True`, but is currently rejected before
loading data: historical availability and revision history are unavailable.
See `phase3-corporate-actions-and-price-scales.md` for the detailed audit.

The opt-in `revision_raw_research` path produces a v3 observed-input manifest
with per-decision selected revision records. It is not complete or immutable,
and strict point-in-time runs and complete reproduction remain disabled. See
`phase3-revision-raw-research.md` for the explicit limitations.
