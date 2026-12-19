# Performance — Measured Results

All numbers below were produced by `tests/test_data_performance.py`
in a single pytest run on the reference environment. **No assumed or
hard-coded figures** — re-run the suite to reproduce:

```bash
python3 -m pytest tests/test_data_performance.py -o addopts="" -s
# look for the line: DATA_PERF_REPORT {…}
```

## Measurement environment

| Item | Value |
|---|---|
| Python | CPython 3.11.2 |
| SQLite | 3.40.1 |
| OS / arch | Linux 6.1.158+, x86_64 |
| CPUs | 2 |
| Storage | sandbox workspace filesystem (WAL, `synchronous=NORMAL`) |
| Runtime deps | none (stdlib only) |

## Results (this run)

### Bulk insert & queries (5 000-row table)

| Metric | Measured |
|---|---|
| Bulk insert 5 000 rows (single txn) | **0.376 s → 13 283 rows/s** |
| Peak Python memory during bulk insert | **6.21 MiB** |
| Point get (PK) p50 / p95 | **0.0088 / 0.0128 ms** |
| Page query (50 rows, offset 2 000) p50 / p95 | **0.784 / 0.864 ms** (max 1.24 ms) |
| Filtered query (50 % selectivity, limit 100) p50 / p95 | **0.191 / 0.220 ms** |

### Concurrency (3 readers + 2 writers, 1 s window)

| Metric | Measured |
|---|---|
| Total operations | 7 467 (2 232 reads + 5 235 writes) |
| Throughput | **7 444 ops/s** |
| Errors | **0** (no `DataBusyError` surfaced — busy-retry absorbed contention) |

### Vector search (2 000 vectors × 64 dims, exact cosine)

| Metric | Measured |
|---|---|
| Insert (loop) | 0.149 s → 13 425 vec/s |
| Batch insert (one txn) | 0.179 s → 11 168 vec/s |
| Top-K search p50 / p95 | **32.06 / 44.99 ms** |
| Accuracy at scale | top-1 of query = exact self-match (rank 1) |

### Cache (10 000 entries, `max_entries=20 000` policy)

| Metric | Measured |
|---|---|
| puts | 0.0776 s → **128 881 puts/s** |
| get p50 / p95 | **0.0029 / 0.0048 ms** |
| Sampled hit rate | 100 % (working set resident) |
| Default policy (512) under 5 000 writes | size ≤ 512, evictions > 0 (LRU cap holds) |

### File storage (40 objects, 1 KiB–1 MiB, 12.7 MiB logical)

| Metric | Measured |
|---|---|
| Write throughput | 0.0293 s → **432 MiB/s** (fsync+atomic replace) |
| Read (all objects, checksum verified) | 0.016 s |
| `verify()` full disk scan | 0.019 s |
| Stored vs logical bytes | 13 281 280 = 13 281 280 (sidecars inline in this run) |

## Methodology & honest limits

- latencies measured with `time.perf_counter()` around single calls,
  20 warmups + 100–1 000 rounds, reported as p50/p95;
- assertions in the test use **generous sanity ceilings** (e.g. p95 <
  500 ms) — they prove the path works at scale, they are not
  benchmark claims;
- vector search is an exact scan: p50 grows linearly with corpus
  size — the number above is valid *for 2 000 × 64* only;
- numbers vary with machine load; the report line printed by the test
  is the source of truth for any given run.
