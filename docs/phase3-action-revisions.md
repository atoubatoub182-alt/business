# Corporate-action observation revisions (partial)

`market.actions.record_revision` appends source-specific observations using the
existing market repository. Each requires instrument, provider, source
reference, provider-scoped event ID, sequential revision number, action type,
effective timestamp, publication timestamp and availability timestamp.
Timestamps must be timezone-aware and are normalized to UTC. Availability
cannot precede publication. The service records local ingestion time itself;
it never infers availability from effective time. Splits/reverse splits require
a positive finite ratio, and cash dividends require a nonnegative finite amount
and explicit three-letter currency. Unsupported action types are rejected.
Revision identity includes namespace, instrument, provider, event and version.
A repeated identical revision is idempotent; conflicting content is rejected.
Each revision after the first requires its immediate predecessor to exist.

`revisions_as_of(instrument_id, at=...)` returns the highest revision per
provider/event for which **both** source availability and local ingestion are
at or before the requested instant. It does not filter by effective time:
knowledge of an announced future action and economic application are separate
operations. Competing providers remain separate; this service does not resolve
conflicts. Queries are bounded to 10,000 stored observations per instrument.
Timestamps and source references are asserted input, not independently verified
evidence of actual publication or availability.

These revisions coexist with legacy action records in the same market store.
Legacy `record`, `list`, adjustment and backtesting do **not** consume this
revision history. Existing historical actions are not migrated or given
invented availability timestamps. No point-in-time backtest is enabled by this
change; `require_point_in_time=True` continues to fail closed. Bars still lack
complete availability/revision metadata, and the raw-price accounting and
feature path, immutable snapshots, action economic treatment, calendar and
price-scale validation remain unfinished. The API is not a replacement for
point-in-time verification, source provenance review, or the existing evidence
system. No live providers have been verified.

An opt-in `revision_raw_research` backtest path now queries revisions at each
simulated decision bar. It is explicitly unevaluable, experimental and not
strict: see `phase3-revision-raw-research.md`. The statement above that legacy
backtesting does not consume these revisions remains true of the default legacy
path; no legacy records were migrated.
