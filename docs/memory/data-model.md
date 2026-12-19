# Data Model

## Canonical models (`models.py`)

14 frozen dataclasses, all with tz-aware ISO timestamps, explicit
versions, typed/Decimal-friendly values, integrity hashes:

| Model | Key fields |
|-------|-----------|
| `KnowledgeEntity` | entity_id, entity_type, canonical_name, norm_name, aliases, identifiers, identity_state, version, merge_history |
| `KnowledgeFact` | fact_id, subject_id, predicate, object_value, data_type, units, currency, valid_from/to, recorded_at, source/evidence/claim refs, verification_state, review_state, version, supersession, derivation |
| `KnowledgeRelationship` | rel_id, from_id, to_id, rel_type, valid_from/to, status, evidence/source refs, properties, version |
| `KnowledgeEvent` | event_id, event_type (12 categories), title, occurred_at, published_at, dedup_key, entity/instrument ids, payload, version |
| `KnowledgeAnalysis` | analysis_id, analysis_type, title, methodology_version, assumptions, evaluated_at, model/provider, outputs, limitations, evidence refs |
| `KnowledgeObservation` | observation_id, kind, category, key, value (redacted), observed_at |
| `TaskContext` | task_id, workspace, objective, state, TTL, preferences (redacted) |
| `KnowledgeCollection` | collection_id, name, description, tags, access_policy, version |
| `KnowledgeRevision` | revision_id, object_type, object_id, version, change_kind, **snapshot of previous state**, changed_at, actor, note |
| `KnowledgeEvidenceRef` / `KnowledgeSourceRef` / `KnowledgeClaimRef` | reference value objects |
| `KnowledgeDerivation` | method, model/provider, confidence |
| `KnowledgeSnapshot` | snapshot_id, scope, as_of, mode, digest, rows |

JSON columns are used **only** for controlled extensible metadata
(`metadata`, `properties`, `payload`, `assumptions`); everything
queryable is a real column with an index.

## Store (`store.py`)

20 tables (all `memory_`-prefixed, namespace-scoped) + FTS5:

```
memory_entities, memory_aliases, memory_identifiers,
memory_merge_history, memory_facts, memory_relationships,
memory_events, memory_analyses, memory_observations,
memory_task_context, memory_revisions, memory_edges,
memory_collections, memory_collection_members,
memory_ingestion_batches, memory_ingestion_items,
memory_cleanup_runs, memory_snapshots,
memory_search_docs, memory_fts (FTS5 virtual table)
```

- `ensure_schemas()` is idempotent; FTS5 creation failure degrades
  to `_fts_supported=False` with LIKE fallback (never a crash).
- `_upsert(table, pk, row)` → `(row, created)`; fact rows hold the
  *current* version, history lives in append-only
  `memory_revisions`.
- Enum columns round-trip through `.coerce` classmethods; JSON via
  `json.dumps(sort_keys=True)`.

## Integrity

- Content-hash IDs: `ent-`, `fact-`, `evt-`, `gedge-`, `snap-`,
  `rev-`, `lp-` prefixes; identical content → identical id →
  idempotent writes.
- `run_integrity_check()` verifies graph edges, dangling fact
  subjects, per-table counts; cleanup executes it as a **gate**.
