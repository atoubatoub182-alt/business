# Performance (measured)

Environment: **CPython 3.11.2, SQLite 3.40.1, Linux x86_64 sandbox,
2 CPUs** — measured by `tests/test_acquire_performance.py`
(`pytest -s` prints the `ACQ_PERF` lines).

## Batch throughput

| Workload | Measured |
|----------|----------|
| 200 forced pipeline requests (mock provider, full 14 stages incl. store + provenance + events) | **0.159 s → 1,262 req/s** |
| Single-request pipeline p50 (10 runs) | **0.97 ms** |
| 8 concurrent jobs (threads) | all COMPLETED, 0 errors, **0.022 s** wall |
| Store `upsert_price` × 500 distinct slots | **0.124 s → 4,017 rows/s** |

Reproduce:

```bash
python3 -m pytest tests/test_acquire_performance.py -o addopts="" -s
```

## Bounded memory

| Structure | Bound |
|-----------|-------|
| Latency reservoir (per provider) | 512 samples (fixed deque) |
| Monitor job history | `history=200` default (deque) |
| `list_prices` page cap | 1 000 rows (matches omar_data page limits) |
| `records_by_category` | 500 rows/page |
| HTTP responses | `max_bytes` default 5 MB, enforced client-side |
| Cache entries | per-category TTLs (see storage-cache.md) |

Batch jobs stream outcomes into a list proportional to request count
(caller-controlled); the engine never buffers raw payloads beyond the
records it persists.

## Throughput notes

* Rate limiting is the deliberate throughput ceiling: provider specs
  (default 5 req/s conservative) throttle live providers; tests
  override to generous local limits so batch tests measure the
  pipeline, not the limiter.
* Cache hits bypass provider+limiter entirely — repeat reads cost one
  SQLite/ResponseCache lookup.
* WAL SQLite keeps concurrent readers non-blocking (Phase 1.3
  engine characteristics carry over: bulk 13k rows/s, cache 161k
  puts/s measured in Phase 1.3).
