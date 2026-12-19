# Memory Classes

Seven knowledge classes with explicit boundaries (see also the
canonical model in [data-model.md](data-model.md)).

## A. Entity
Companies, ETFs, crypto, currencies, commodities, countries,
central banks, regulators, indicators, institutions.
- Canonical `ent-…` ID; names/aliases/tickers/exchanges; verified
  external IDs (`ExternalIdentifier` normalizes id_type/id_value/
  exchange on construction).
- Versioned, evidence-backed, identity confidence, merge history
  (`merge`/`revert_merge` in `entities.py`).
- **Never auto-merge on name/ticker similarity** — merges require
  a shared verified identifier or raise `MergeError`. Ambiguous
  identities stay `AMBIGUOUS` for review.

## B. Fact
Subject/predicate/object triples with data type (Decimal-friendly),
units, currency, validity interval (`valid_from`/`valid_to`),
`recorded_at` (system time), source/evidence/claim refs,
verification state (the 11-value `omar_evidence` vocabulary),
review state, version + supersession, derivation metadata.
- Evidence refs are **never dropped** by revisions (they merge).
- Missing ≠ 0: a fact absent from the store is *unknown*; nothing
  defaults to zero.
- Unverified stays unverified — only `MemoryUpdateEngine.
  sync_verification` (evidence-rank driven) may raise state.

## C. Relationship
Typed edges between entities/instruments (`OWNS`, `LISTED_ON`,
`REGULATED_BY`, …) with validity window, evidence refs, status
(`active`/`invalidated`), append-only revisions.
- Significant relationships require evidence
  (`SIGNIFICANT` types without evidence → `RelationshipValidationError`).
- `invalidate()` snapshots the previous state first, then sets
  `valid_to` + status — history is never erased.

## D. Event
12 categories (earnings, filings, corporate actions, M&A,
leadership, product, economic, central-bank, regulatory, material,
condition change, other). Dedup key, entity/instrument links,
evidence refs, revisions (previous title/payload snapshotted).

## E. Analytical
`KnowledgeAnalysis`: methodology + version, assumptions,
evaluated-at, model/provider metadata when AI-assisted, outputs,
limitations. Stored as **historical observations** in context —
old conclusions are never presented as current facts.

## F. Operational
`KnowledgeObservation` (acquisition/provider/workflow diagnostics)
with secret redaction on record; task results. Never stores keys
or credentials.

## G. Session context
`TaskContext`: workspace-scoped, short-lived (TTL + completion),
separate tables from durable knowledge, cross-workspace access
raises `PermissionError`. Never part of shared knowledge search.
