# Semantic Search — Availability Honesty

`SemanticSearchService` (`retrieval.py`) is a **pluggable** vector
search. It is fully implemented but *unavailable by default* — and
says so.

## Status contract

```python
mod.semantic.status() → {
  "implemented": True,     # code path exists and is tested
  "available": False,      # no embedding provider bound
  "configured": False,
  "operational": False,    # never True from an interface alone
  "live_verified": False,  # never True offline
  "is_test_double": False,
  "note": "semantic search unavailable: no embedding provider bound",
}
```

- `search()` / `index()` raise `RuntimeError("semantic search
  unavailable: …")` when no provider is bound — they never
  fabricate vectors or fall back silently.
- `bind(provider)` validates the contract: `model_id` non-empty,
  `dimension` in 1..4096, callable `embed(texts)`.
- `index()` validates each embedding length against the bound
  dimension (`dimension mismatch` → `ValueError`).
- Every stored vector row records `model_id`, `dimension`,
  timestamps — real-only metadata, no invented provenance.

## Test doubles

`omar_data.vectors.DeterministicTestEmbedder(dimension=32,
model_id="test-hash")` is the sanctioned offline double. When
bound, `status()` reports `available=True` **and**
`is_test_double=True`, `operational=False` — a hash embedder is
never presented as live semantic capability. Tests assert search
returns `model_id="test-hash"` and `method="semantic"` metadata.

## Provider contract (for real providers later)

```python
class Provider:
    model_id: str
    dimension: int
    def embed(self, texts: list[str]) -> list[list[float]]: ...
```

No paid service, no hidden network call, no default provider ships
with this package. When none is configured:

- `get_memory_health()` / `monitor.capabilities()` show
  `semantic_search: {implemented: True, available: False, …}`.
- Retrieval falls back to structured + lexical and labels the
  result accordingly — lexical is never relabelled semantic.

## Dimension & threshold policy

Search takes `min_score` (default 0.3) and a bounded candidate
k — both explicit, never tuned behind the caller's back.
