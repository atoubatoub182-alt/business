# Performance

## Built-in bounds (why memory stays flat)

- Every list/search API caps at `MAX_PAGE`; retrieval default
  limits + offset paging; graph traversal depth ≤ 12 and nodes ≤
  5000 with `truncated` reporting.
- Ingestion is per-record streaming — no whole-DB loads, no
  unbounded batch materialization.
- In-memory learning buffers are capped (patterns ≤ 500,
  extraction attempts ≤ 500, assertion map bounded by distinct
  fact ids).
- FTS5 index serves free-text; LIKE fallback is a bounded scan of
  indexed docs.

## Test suite (`tests/test_memory_performance.py`)

CI-safe **generosity** (asserts scalability properties, not tight
wall-clock):

| Scenario | Assertion |
|----------|-----------|
| 200-record batch ingest | completes < 30 s, all accepted |
| Re-ingest 100 records | all `duplicates`, < 30 s |
| Second equal-size batch | no super-linear growth vs first |
| 50 resolutions over 150 entities | < 30 s |
| 50 repeated retrievals (100 facts) | < 30 s, limits respected |
| Deep pagination | bounded refusal or bounded page |
| 300-wide star traversal | node cap honoured, < 15 s |
| 200-deep chain traversal | depth-bounded result, < 15 s |
| Context assembly over 200 facts | < 15 s, budget respected |
| 8 concurrent read threads | zero errors |
| Concurrent reader + writer | zero errors |
| 600 patterns / 700 attempts | buffers stay ≤ 500 |
| 300-fact search | ≤ 25 items returned, count reported |

## Benchmark method (for real numbers)

Reproduce on target hardware:

```bash
python3 -m pytest tests/test_memory_performance.py -o addopts="" -q
python3 docs/memory/examples.py   # end-to-end timings printed
```

This package ships **no fabricated benchmark numbers**. Exact
measurements belong here only after being produced on real
hardware with the commands above — the current document therefore
reports assertions and method, not invented milliseconds.
