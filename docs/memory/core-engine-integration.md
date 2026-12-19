# CoreEngine Integration

## Module

`MemoryKnowledgeModule` (module id `memory.knowledge`) declares
required dependencies on `data.infrastructure` and
`evidence.truth` — engine start fails fast with
`MissingDependencyError` when either is absent (tested).

## 21 services (`omar_memory.SERVICE_IDS`)

```
memory.entities, memory.resolution, memory.facts,
memory.relationships, memory.events, memory.analyses,
memory.observations, memory.task_context, memory.graph,
memory.updates, memory.ingestion, memory.retrieval,
memory.semantic, memory.context, memory.temporal,
memory.learning, memory.retention, memory.collections,
memory.audit, memory.monitor, memory.module
```

All resolve after `engine.start()`; health is `OK` with per-table
counts, `DEGRADED` on partial issues, `FAILED` on broken state.

## Lifecycle (tested)

1. `CoreEngine(cfg)` → register Data → Evidence → Memory.
2. `start()` → dependency plan → schemas → service wiring →
   activation.
3. Knowledge ops → persist → emit `memory.*` events.
4. `stop()` → service cleanup with no-arg `close()` contract
   (the Phase 1.6 shutdown fix: repository teardown uses
   `complete_task`, never a required-arg `close`).

## Events (schema `memory.v1`)

| Topic | Emitted when |
|-------|--------------|
| `memory.entity_created` / `entity_updated` / `entity_merged` | entity lifecycle |
| `memory.fact_recorded` / `fact_revised` / `fact_superseded` | fact lifecycle |
| `memory.relationship_created` / `relationship_invalidated` | edge lifecycle |
| `memory.event_recorded` | event recorded |
| `memory.ingestion_completed` / `ingestion_failed` | batch done |
| `memory.knowledge_gap_detected` | gap scan finds missing fields |
| `memory.retrieval_completed` | retrieval served |
| `memory.context_assembled` | bundle built (with used ids) |
| `memory.integrity_error` | integrity/cleanup gate failure |
| `memory.cleanup_completed` / `retention_archived` | retention ops |

**Persist-before-publish**: success events fire only after the
row is durable (tested by reading back inside the flow).

## Discovery & health

- `mod.health()` → `ModuleHealth` with counts + capability flags.
- `mod.status_report()` → policies, graph, retention, learning,
  semantic, capabilities.
- `mod.get_memory_health()` → facade combining status +
  `monitor.capabilities()` (implemented / available / configured /
  operational / live_verified kept distinct).
