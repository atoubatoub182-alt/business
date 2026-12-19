# Evidence Relationship Graph

Persistent edges in one `evidence_edges` table (no external graph
database), created through `omar_data` repositories.

## Relationship types

`SUPPORTS, CONTRADICTS, DERIVED_FROM, DUPLICATES, REVISES,
SUPERSEDES, REFERENCES, DEPENDS_ON, SAME_UPSTREAM_SOURCE, RELATED_TO`

## Nodes

`EvidenceGraph.node_kind(id)` resolves `evidence | claim | source |
conflict | external | missing`. External nodes use explicit
namespaces (`instrument:…`, `period:…`, `source:…` as source ids are
plain). Linking an unknown plain id raises `GraphError`.

## Linking

```python
graph.link(from_id, to_id, rel_type, **metadata)  # → (edge, created)
```

- edge id = hash(from, to, rel) → **idempotent**;
- DB unique index on `(from_id, to_id, rel_type)` rejects duplicates;
- self-edges rejected at the model layer;
- each *created* edge emits `evidence.graph_updated`.

## Traversal (bounded + deterministic + cycle-safe)

```python
graph.traverse(start, rel_type=…, max_depth=…, direction=out|in|both,
               limit=…) → {start, nodes[{id, depth, kind}], edges[],
                          missing_nodes[], cycles_detected,
                          cycle_count, truncated, depth_reached,
                          node_count}
```

- `max_depth` capped by policy `max_graph_depth` (default 6);
- `limit` capped by policy `max_graph_nodes` (default 500);
- BFS with a visited set — cycles terminate (`cycles_detected=True`,
  each node visited once, deterministic sorted order);
- missing endpoints are reported in `missing_nodes[]`, never dropped
  silently;
- invalid direction → `GraphTraversalError`; missing start node →
  `GraphTraversalError`.

```python
graph.chain_for_claim(claim_id)  # evidence chain + SUPPORTS/DERIVED edges
graph.integrity_check()          # duplicates, self-loops, missing nodes
```

`integrity_check()` returns `{edges_checked, duplicate_triples,
self_loops, missing_nodes, ok}` — tests forge a dangling edge and
assert `ok=False` with the missing id listed.
