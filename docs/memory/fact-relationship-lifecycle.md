# Fact & Relationship Lifecycle

## Facts

### Record (idempotent)
`record_fact(subject, predicate, value, …)` builds a
`KnowledgeFact` whose `fact_id` is a content hash over
(subject, predicate, value, type, units, currency, validity) —
identical content → same id → `created=False`, no duplicate row.

### Revise (append-only)
`revise_fact(fact_id, value=…, evidence_refs=…, recorded_at=…)`
1. snapshots the **previous** state into `memory_revisions`
   (change_kind: `corrected` / `historical_revision` /
   `source_correction` / `interpretation` / `methodology`),
2. writes a new version of the fact row,
3. emits `memory.fact_revised`.

Evidence refs **merge** — a revision can only add evidence unless
explicitly replaced via metadata. The previous value is never
deleted: reconstruction reads revision snapshots.

### Supersede / verify
- `supersede(old, new, reason)` links old → replacement without
  deleting the old row; a fact that already has a replacement
  cannot be superseded again (`FactStateError`).
- `set_verification` only accepts the `omar_evidence` 11-value
  vocabulary; `MemoryUpdateEngine.sync_verification` raises state
  strictly through evidence-backed claim ranks.

### States
`active` → `archived` (logical, restorable) / `superseded`
(with `superseded_by` link). Disputed facts carry
`verification_state=disputed` and are excluded from every
automatic removal path.

## Relationships

- Validity window `valid_from`/`valid_to` + `status`.
- `record_relationship` validates both endpoints (memory-prefixed
  ids must exist; evidence/acquire namespaces are opaque) and
  rejects self-edges.
- `SIGNIFICANT` relationship types require evidence refs.
- `invalidate(rel_id, reason, at)` snapshots the previous state
  first, then sets `valid_to` and `status=invalidated`; the row
  remains queryable with `status=None` (history preserved).
- `revise_properties` bumps version with a revision row.

## Rules

- No significant inference without evidence.
- Old conclusions ≠ current facts: analyses stay labelled
  `HISTORICAL OBSERVATION` in any assembled context.
- Revisions are deterministic: same inputs → same content-hash ids
  → idempotent replays.
