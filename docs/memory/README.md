# Memory & Knowledge Infrastructure (Phase 1.6 — `omar_memory`)

Persistent, structured, queryable, versioned, evidence-linked
knowledge for OMAR: what OMAR knows about a company, instrument,
event or relationship; which facts are valid now vs believed at a
past time; the evidence behind every fact; how revisions preserve
history; how retrieval and context assembly stay honest.

## Guides

| # | Guide | Covers |
|---|-------|--------|
| 1 | [architecture.md](architecture.md) | Package layout, services, data flow |
| 2 | [memory-classes.md](memory-classes.md) | Entity/Fact/Relationship/Event/Analytical/Operational/Session |
| 3 | [data-model.md](data-model.md) | 14 `Knowledge*` models, 20 tables, FTS5 |
| 4 | [entity-identity.md](entity-identity.md) | Canonical IDs, resolution, merges |
| 5 | [fact-relationship-lifecycle.md](fact-relationship-lifecycle.md) | Versions, validity, evidence refs |
| 6 | [ingestion.md](ingestion.md) | 18-step pipeline, idempotency, partial success |
| 7 | [updates.md](updates.md) | Update engine decisions, append-only history |
| 8 | [graph.md](graph.md) | Edges, traversal, cycles, integrity |
| 9 | [retrieval.md](retrieval.md) | Structured + lexical + hybrid ranking |
| 10 | [lexical-search.md](lexical-search.md) | FTS5, query safety, LIKE fallback |
| 11 | [semantic-search.md](semantic-search.md) | Availability honesty, provider contract |
| 12 | [context-assembly.md](context-assembly.md) | Labels, budgets, contradictions |
| 13 | [historical-reconstruction.md](historical-reconstruction.md) | As-of queries, snapshots, no look-ahead |
| 14 | [learning-policies.md](learning-policies.md) | Admission policies, gaps, patterns |
| 15 | [retention.md](retention.md) | Classes, dry-run cleanup, archival |
| 16 | [security.md](security.md) | Injection, redaction, isolation, bounds |
| 17 | [public-api.md](public-api.md) | Module facade surface |
| 18 | [core-engine-integration.md](core-engine-integration.md) | 21 services, events, lifecycle |
| 19 | [performance.md](performance.md) | Bounds, concurrency, benchmark method |
| 20 | [limitations.md](limitations.md) | Known limits and non-claims |
| 21 | [examples.md](examples.md) | The 12 runnable examples |

Run all examples offline:

```bash
python3 docs/memory/examples.py
```

Test suites (offline, deterministic):

```bash
python3 -m pytest tests/test_memory_*.py -o addopts="" -q
```

## Non-negotiables encoded in this package

- Evidence references are never dropped; unverified knowledge stays
  unverified; disputed knowledge is never auto-removed.
- Historical facts and revision chains are append-only — nothing is
  overwritten in place.
- Semantic search reports **unavailable** unless a real embedding
  provider is bound; lexical results are never labelled semantic.
- Cleanup runs a graph-integrity gate **before** any destructive
  action and defaults to dry-run.
- No capability is claimed operational merely because its interface
  exists (see [limitations.md](limitations.md)).
