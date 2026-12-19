# Vector Storage

`omar_data.vectors` — local, exact vector storage and similarity
search on SQLite. **No embeddings are ever invented.**

## Honest status

- **Available:** storing vectors you already have, exact cosine /
  dot-product top-K search, metadata filters, namespaces, dimension
  validation, batch operations.
- **Not available:** embedding *creation*. This environment has no
  embedding provider connected (Phase 1.2 verified: GPT-6 Astra has
  no embeddings endpoint; no other provider/credentials exist).
  `DeterministicTestEmbedder` exists **only for tests** and is
  documented as synthetic — production code paths accept real vectors
  from a caller-supplied provider.
- **Not implemented:** pgvector / remote vector services —
  `VectorStore` is the interface a future backend would implement.

## API

```python
from omar_data import VectorRecord

vectors = engine.get_service("data.vectors")   # SqliteVectorStore
vectors.upsert(VectorRecord(
    id="doc-1", namespace="research",
    vector=(0.1, 0.2, ...),                   # real vector, caller-supplied
    metadata={"lang": "en", "topic": "fx"},
    model="text-embedding-3-large",           # provenance of the embedding
))
vectors.upsert_batch([...])                   # one transaction
vectors.search(query_vec, namespace="research", k=10,
               metric="cosine",               # or "dot"
               filters={"lang": "en"},
               min_score=0.5)
vectors.get("research", "doc-1")
vectors.delete("research", "doc-1")
vectors.count(namespace="research")
vectors.namespaces()                          # index management
vectors.delete_namespace("research")          # bulk cleanup
```

## Guarantees

| Guarantee | Detail |
|---|---|
| dimension validation | store constructed with `dimension=N` (or `max_dimension=N`); mismatched vectors → `DataValidationError`; over `max_dimension` → `DataLimitError`; `dimension=0` rejected at construction |
| empty/invalid vectors | NaN/Inf/non-numeric/empty → `DataValidationError` before storage |
| namespace isolation | every query carries `namespace=`; records from other namespaces are invisible |
| deterministic results | ties broken by record id ascending — repeated searches return identical order |
| ranking | cosine = normalized dot; results sorted by score desc, then id |
| metadata filters | exact-match `filters={...}` applied before ranking |
| vector metadata | `model`, `created_at`, `updated_at`, arbitrary `metadata` JSON stored alongside — provenance of *how the embedding was made* |

## Query performance

Search is an exact scan (no ANN index) — correct by construction.
At 2 000 × 64-d vectors the measured p50 is ≈ 32 ms, p95 ≈ 45 ms on
the reference environment ([performance.md](performance.md)); for
million-scale corpora a future backend (pgvector/HNSW) would slot in
behind the same `VectorStore` interface.

## Evidence

`tests/test_data_vectors.py` (44 tests): roundtrip, cosine/dot
accuracy, top-K ordering, filters, dimension mismatch, empty/NaN
vectors, namespace isolation, batch ops, no-invented-embeddings.
