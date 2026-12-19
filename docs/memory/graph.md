# Knowledge Graph

`KnowledgeGraph` (`graph.py`) persists typed edges in
`memory_edges` — a memory-owned table. The `omar_evidence` graph is
reused for evidence-level linkage and is never modified here.

## Edge types (`types.py`)

18 extensible types: `OWNS`, `SUBSIDIARY_OF`, `LISTED_ON`,
`REGULATED_BY`, `SUPPLIES`, `SUPPORTED_BY`, `CONTRADICTED_BY`,
`SUPERSEDES`, `RELATED_TO`, … The registry is extensible —
**extensible is not permission to infer**: new types still require
evidence for significant relationships.

## Properties

- Stable content-hash edge IDs: `gedge-{sha(f,t,r)[:32]}` —
  linking the same pair twice is idempotent (`created=False`).
- Temporal: `valid_from`/`valid_to` + `status`.
- Evidence-backed: `evidence_refs` column; self-edges rejected;
  unknown memory-prefixed endpoints rejected (dangling refs fail
  fast).
- Versioned properties via `revise_properties` (revision row).

## Traversal

```
traverse(start, max_depth=3, direction=out|in|both,
         rel_type=None, limit=…)
```

- Deterministic BFS: neighbors sorted by (rel_type, edge_id);
  visited dict keyed by node with depth → same input, same output.
- **Bounds**: depth hard-capped at 12 (`max_depth` property),
  nodes at `max_nodes` (≤ 5000) — `truncated: true` when cut.
- **Cycle detection**: back-edges counted, `cycles_detected: true`,
  each node visited once (no infinite loops).
- Missing endpoints listed in `missing_nodes` rather than crashing.

## Queries (tested)

Entity relations, org→instruments, events affecting an entity,
evidence chains (`chain_for_claim`), relations changed in a range
(via [temporal](historical-reconstruction.md)).

## Integrity

`integrity_check()` reports `duplicates`, `self_loops`,
`missing_nodes`, `ok`. `run_integrity_check()` combines graph +
store checks and records problems to the monitor. Retention runs
this check **before** any destructive cleanup
([retention.md](retention.md)).
