# Architecture

`omar_memory` is the Phase 1.6 knowledge layer: a CoreEngine module
(`MemoryKnowledgeModule`) that composes 21 services over the
`omar_data` SQLite store, with all durable knowledge evidence-linked
through `omar_evidence`.

```
CoreEngine
├── data.infrastructure   (DatabaseEngine, RepositoryFactory, vectors)
├── evidence.truth        (EvidenceRegistry, Claims, Verification, Graph, Provenance)
└── memory.knowledge      ← this package
    ├── MemoryStore (store.py)        20 tables + memory_fts (FTS5)
    ├── EntityRegistry (entities.py)  canonical identity + merge
    ├── EntityResolutionService (resolution.py)
    ├── FactRepository (facts.py)     append-only revisions
    ├── RelationshipRepository (relationships.py)
    ├── EventRepository (events.py)   dedup + revisions
    ├── AnalysisRepository / ObservationRepository / TaskContextRepository (analysis.py)
    ├── KnowledgeGraph (graph.py)     persistent edges, bounded traversal
    ├── MemoryUpdateEngine (updates.py)  8 update decisions
    ├── IngestionPipeline (ingestion.py) 18 steps, partial success
    ├── RetrievalService (retrieval.py)   structured + lexical + hybrid
    ├── SemanticSearchService (retrieval.py) honest availability
    ├── ContextAssemblyService (context.py) labels + budgets
    ├── TemporalMemoryService (temporal.py) as-of, snapshots, revisions
    ├── MemoryLearningService (learning.py) admission policies, gaps
    ├── RetentionService (retention.py)     dry-run cleanup, archival
    ├── CollectionService (collections.py)  reference sets
    ├── MemoryMonitor (monitor.py)          counters + capability flags
    ├── MemoryAuditService (audit.py)       delegates to evidence provenance
    └── MemoryKnowledgeModule (module.py)   facade + lifecycle
```

## Design rules

1. **Single store.** Everything persists through `omar_data`'s
   `DatabaseEngine` — no second DB engine, no external services.
2. **Reuse, don't duplicate.** Evidence, claims, verification
   status vocabulary, provenance, security redaction and the
   evidence graph all come from `omar_evidence`; instrument
   identifiers come from `omar_acquire` conventions.
3. **Persist before publishing.** Success events
   (`memory.fact_recorded`, …) fire only after the row is durable.
4. **Bounded everywhere.** Every query, traversal and scan has a
   limit; every in-memory buffer has a cap.
5. **Honest labels.** Verification state, method availability and
   capability flags report what is *actually* configured and
   operational, never what an interface merely exists for.

## Data flow

```
new knowledge ─→ ingestion (validate → resolve → dedupe → …)
                  │            ↓
                  │      update engine (add/confirm/revise/…)
                  │            ↓
                  └──→ MemoryStore (fact rows + append-only memory_revisions)
                            ↓
                     index (memory_search_docs + memory_fts)
                            ↓
              retrieval / context assembly / temporal reconstruction
                            ↓
                     events (memory.* schema memory.v1)
```
