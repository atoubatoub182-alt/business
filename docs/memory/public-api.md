# Public API

`MemoryKnowledgeModule` facade — explicit, result-typed, no
capability-claiming methods.

## Knowledge lifecycle

| Method | Returns |
|--------|---------|
| `create_entity(type, name, …)` | `(KnowledgeEntity, created)` |
| `resolve_entity(name, …)` | `ResolutionResult` (state/candidates/conflicts) |
| `get_entity(id)` / `search_entities(query=…)` | entity / list |
| `record_fact(subject, predicate, value, …)` | `(KnowledgeFact, created)` — idempotent |
| `revise_fact(fact_id, value=…, …)` | `KnowledgeFact` (append-only) |
| `get_fact(id)` / `search_facts(subject_id=…, …)` | fact / list |
| `record_relationship(from, to, type, …)` | `(KnowledgeRelationship, created)` |
| `query_relationships(**filters)` | list |
| `record_event(type, title, occurred_at, …)` | `(KnowledgeEvent, created)` |
| `search_events(query=None, …)` | list |
| `ingest_knowledge(payload)` | `IngestionReport` |
| `update_knowledge(incoming)` | `UpdateResult` |

## Retrieval & context

| Method | Returns |
|--------|---------|
| `retrieve_context` / `assemble_context` | `ContextBundle` |
| `reconstruct_as_of(entity_id, at)` | as-of entity view |
| `fact_as_of(fact_id, at)` | belief state at `at` |
| `create_snapshot(scope=…, subject=…, at=…)` | `(KnowledgeSnapshot, created)` |
| `revisions_of(type, id)` | revision dicts (append-only) |

## Collections (references, never sources of truth)

`create_collection(name, …)`, `add_to_collection(col_id,
object_id)`, `get_collection(col_id)`; membership rows via
`mod.collections.items(col_id)`.

## Operations & health

`run_integrity_check()`, `preview_cleanup(class)`,
`execute_cleanup(class, dry_run=…)`, `get_memory_health()`,
plus service-level accessors (`mod.graph`, `mod.retrieval`,
`mod.temporal`, `mod.learning`, `mod.retention`, `mod.collections`,
`mod.semantic`, `mod.monitor`, `mod.audit`).

## Explicit non-APIs

There is deliberately **no** `verify_anything()` / `auto_merge()` /
`guarantee_*` / `real_time_*` method (tested): nothing in the
surface claims verification, merging or liveness that the
implementation cannot deliver.
