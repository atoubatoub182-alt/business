# Entity Identity & Resolution

## Canonical identity

Every entity gets a content-addressed `ent-…` ID at creation.
Identity = `entity_type` + normalized name + case-insensitive
country (exact-identity dedup in `entities.py`): identical inputs
return the existing entity with `created=False`.

`normalize_name()` (from `models.py`) lowercases, strips punctuation
and legal suffixes (inc/incorporated/corp/…/cooperative/partnership),
collapses whitespace. External identifiers normalize in
`ExternalIdentifier.__post_init__` (id_type lowercase, id_value
canonical per type, exchange uppercase) so `find_by_identifier`
always matches stored forms.

## Resolution states (`resolution.py`)

`EntityResolutionService.resolve(name, entity_type=…)` returns a
reviewable `ResolutionResult`: **state**, method, confidence,
candidates (with matching + conflicting attributes), evidence,
note.

| State | Trigger |
|-------|---------|
| `resolved` | verified external ID match (1.0) → exact norm_name (0.99) → alias (0.95) |
| `ambiguous` | token jaccard ≥ 0.85 between distinct candidates, or two entities share a name in different countries |
| `rejected` | conflicting same-kind identifiers (e.g. two ISINs) — reported as `identifier:isin:…` conflict |
| `unresolved` | no candidate above threshold (with `create_if_missing=False`) |

Instruments reuse `omar_acquire` identifiers —
`resolve_or_create_instrument("equity:NASDAQ:AAPL")` registers the
`asset:EX:SYMBOL` form as a **verified** instrument ID. There is no
competing identity system.

## Merges

- `merge(canonical_id, duplicate_id, …)` requires a **shared
  verified identifier**; otherwise raises `MergeError`. Name or
  ticker similarity alone never merges (tested).
- Merge history is recorded (reversible): `revert_merge()` restores
  the absorbed entity as canonical.
- Merged-away entities are excluded from normal search
  (`identity_state=merged_away`).

## Guarantees

- Ambiguity is preserved, never guessed away: candidates are
  returned for human/AI review, and AI suggestion
  (`learn_entity_candidate`) runs the same resolver with
  `create_if_missing=False` — it can never create or merge.
- Identity provenance: every identifier carries `verified`,
  `source` and `evidence_id` fields.
