# Data Versioning

`omar_data.versioning.ProvenanceStore` — entity versions, history,
lineage and change detection.

## Model

```python
prov = engine.get_service("data.provenance")

# append a version (auto-increments 1, 2, 3 …)
v1 = prov.record("accounts", "a1", {"balance": "100"},
                 namespace="finance", source="ledger-import",
                 actor="importer",
                 occurred_at="2026-12-01T17:00:00+00:00")
v2 = prov.record("accounts", "a1", {"balance": "120"},
                 namespace="finance", source="manual-edit",
                 actor="analyst", change_summary="top-up")

# identical content does NOT create a phantom version:
again = prov.record("accounts", "a1", {"balance": "120"},
                    namespace="finance")   # -> returns v2 unchanged

prov.latest("accounts", "a1", namespace="finance")          # newest
prov.get_version("accounts", "a1", 1, namespace="finance")  # exact old
prov.history("accounts", "a1", namespace="finance")         # [v2, v1]
prov.lineage("accounts", "a1", namespace="finance")         # v1 -> v2,
                                                            # parent-hash
                                                            # verified
prov.changed_between("accounts", "a1", 1, 2,
                     namespace="finance")                   # True
prov.entities("accounts", namespace="finance")              # id listing
prov.snapshot(namespace="finance")   # reproducible latest-state export
```

## What every version records (`VersionRecord`)

| Field | Meaning |
|---|---|
| `entity_type`, `entity_id`, `namespace`, `version` | identity |
| `payload_hash` | SHA-256 over canonical JSON of the payload — content-based change detection (identical content → `record` reuses the current version) |
| `recorded_at` | **ingestion time** — when the version was written (UTC ISO-8601) |
| `occurred_at` | **event time** — when the financial event happened; passed explicitly, never conflated with ingestion time |
| `source` | origin system / feed |
| `actor` | who made the change |
| `change_summary` | free-text rationale |
| `parent_hash` | lineage edge (previous version's `payload_hash`) |
| `payload` | immutable stored content |

## Reproducibility

- `history()` / `get_version(n)` return the immutable stored payload —
  re-reading an old version returns exactly what was recorded;
- `snapshot()` exports latest versions per entity, deterministically
  sorted and hashed → byte-stable JSON for archiving/diffing;
- `payload_hash` lets you verify an analysis input is unchanged:
  hash the payload you used, compare with the stored hash;
- `lineage()` walks the chain oldest→newest and **raises
  `SchemaError(LINEAGE_BROKEN)`** if any parent-hash link fails —
  tampering with history is detectable.

## Event time vs ingestion time

```python
prov.record(..., occurred_at="2026-12-01T17:00:00+00:00")  # trade date
# recorded_at is stamped by the store = now (ingestion)
```

Queries can address either side; audit rows always use ingestion-side
`recorded_at`. This answers *"when was the data collected vs when did
the event happen"* without any conflation.

## Evidence

`tests/test_data_versioning.py` (30 tests): version chain, history
order, lineage verification (including a broken-lineage detection
case), content-hash change detection, snapshot determinism,
event-vs-ingestion timestamps, audit append-only + redaction.
