"""Group 28: Data performance & scalability — measured, not assumed.

Every number in the emitted report is measured in THIS run on THIS
machine. Assertions use generous sanity ceilings only (they prove the
path works at scale; they are not benchmark claims). The report is
printed as a single JSON line prefixed with ``DATA_PERF_REPORT`` so the
final engineering report can quote actual figures.
"""

from __future__ import annotations

import json
import os
import platform
import statistics
import sys
import threading
import time
import tracemalloc

import pytest

from data_utils import accounts_schema, make_engine, memory_engine, registry_with
from omar_data import (
    DataCache,
    FileStorageEngine,
    Repository,
    ResourceLimits,
    SqliteVectorStore,
    FilterSpec,
    PageRequest,
    MemoryCacheBackend,
)

DIM = 64
VECTORS = 2_000
BULK_ROWS = 5_000
REPORT: dict = {}


def _env() -> dict:
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "sqlite": __import__("sqlite3").sqlite_version,
        "os": f"{platform.system()} {platform.release()}",
        "machine": platform.machine(),
        "cpus": os.cpu_count(),
    }


def _pctl(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    k = min(len(xs) - 1, max(0, int(round(p / 100 * (len(xs) - 1)))))
    return xs[k]


def _latency(fn, *, rounds: int = 200, warmup: int = 20) -> list[float]:
    for _ in range(warmup):
        fn()
    out: list[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t0) * 1000.0)
    return out


def _vectors(n: int, dim: int, seed: int = 12345) -> list[list[float]]:
    """Deterministic pseudo-random unit vectors (no external deps)."""
    out = []
    state = seed
    for _ in range(n):
        row = []
        for _ in range(dim):
            state = (1103515245 * state + 12345) % (2**31)
            row.append((state / (2**31)) - 0.5)
        norm = sum(x * x for x in row) ** 0.5 or 1.0
        out.append([x / norm for x in row])
    return out


class TestBulkInsertAndQueryPerformance:
    def test_bulk_insert_throughput(self, tmp_path):
        tracemalloc.start()
        eng = make_engine(tmp_path, name="perf.sqlite3")
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance",
                          limits=ResourceLimits(max_rows_per_statement=10_000))
        rows = [
            {"id": f"a{i:05d}", "name": f"acct-{i}", "balance": str(i)}
            for i in range(BULK_ROWS)
        ]
        t0 = time.perf_counter()
        repo.insert_many(rows)
        elapsed = time.perf_counter() - t0
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert repo.count() == BULK_ROWS
        REPORT["bulk_insert"] = {
            "rows": BULK_ROWS,
            "seconds": round(elapsed, 4),
            "rows_per_second": round(BULK_ROWS / elapsed, 1),
            "peak_memory_mib": round(peak / (1024 * 1024), 2),
        }
        # sanity: works at scale (generous ceiling, not a benchmark)
        assert elapsed < 30.0
        eng.close()

    def test_paginated_query_latency(self, tmp_path):
        eng = make_engine(tmp_path, name="perf2.sqlite3")
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        repo.insert_many(
            [{"id": f"p{i:05d}", "name": f"n{i}"} for i in range(5_000)]
        )

        def page():
            repo.page(PageRequest(limit=50, offset=2_000))

        lat = _latency(page, rounds=150)
        REPORT["page_query"] = {
            "page_size": 50,
            "table_rows": 5_000,
            "p50_ms": round(_pctl(lat, 50), 4),
            "p95_ms": round(_pctl(lat, 95), 4),
            "max_ms": round(max(lat), 4),
        }
        assert _pctl(lat, 95) < 500.0
        eng.close()

    def test_point_get_latency(self, tmp_path):
        eng = make_engine(tmp_path, name="perf3.sqlite3")
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        repo.insert_many(
            [{"id": f"g{i:05d}", "name": f"n{i}"} for i in range(5_000)]
        )
        lat = _latency(lambda: repo.get("g04999"), rounds=300)
        REPORT["point_get"] = {
            "p50_ms": round(_pctl(lat, 50), 4),
            "p95_ms": round(_pctl(lat, 95), 4),
        }
        assert _pctl(lat, 95) < 250.0
        eng.close()

    def test_filtered_scan_latency(self, tmp_path):
        eng = make_engine(tmp_path, name="perf4.sqlite3")
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        repo.insert_many(
            [{"id": f"f{i:05d}", "name": f"n{i}",
              "active": 1 if i % 2 else 0} for i in range(5_000)]
        )
        lat = _latency(
            lambda: repo.list(
                filters=(FilterSpec("active", "eq", 1),), limit=100
            ),
            rounds=100,
        )
        REPORT["filtered_query"] = {
            "p50_ms": round(_pctl(lat, 50), 4),
            "p95_ms": round(_pctl(lat, 95), 4),
        }
        assert _pctl(lat, 95) < 500.0
        eng.close()


class TestConcurrentPerformance:
    def test_concurrent_reads_and_writes(self, tmp_path):
        eng = make_engine(tmp_path, name="conc.sqlite3")
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        seed = Repository(eng, schema, namespace="finance")
        seed.insert_many(
            [{"id": f"c{i:05d}", "name": "seed"} for i in range(1_000)]
        )
        errors: list[Exception] = []
        ops = {"reads": 0, "writes": 0}
        lock = threading.Lock()
        stop = threading.Event()

        def reader():
            repo = Repository(eng, schema, namespace="finance")
            try:
                while not stop.is_set():
                    repo.page(PageRequest(limit=25))
                    with lock:
                        ops["reads"] += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        def writer(tag: str):
            repo = Repository(eng, schema, namespace="finance")
            i = 0
            try:
                while not stop.is_set():
                    repo.insert({"id": f"{tag}-{i:05d}", "name": "w"})
                    i += 1
                    with lock:
                        ops["writes"] += 1
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=reader) for _ in range(3)]
        threads += [
            threading.Thread(target=writer, args=("wa",)),
            threading.Thread(target=writer, args=("wb",)),
        ]
        t0 = time.perf_counter()
        for t in threads:
            t.start()
        time.sleep(1.0)
        stop.set()
        for t in threads:
            t.join(timeout=10)
        wall = time.perf_counter() - t0
        assert not errors, errors[:3]
        total = ops["reads"] + ops["writes"]
        REPORT["concurrent"] = {
            "wall_seconds": round(wall, 3),
            "readers": 3,
            "writers": 2,
            "reads": ops["reads"],
            "writes": ops["writes"],
            "ops_per_second": round(total / wall, 1),
            "errors": 0,
        }
        assert total > 0
        eng.close()


class TestVectorSearchPerformance:
    def test_vector_search_on_known_set(self, tmp_path):
        eng = make_engine(tmp_path, name="vecperf.sqlite3")
        store = SqliteVectorStore(eng, dimension=DIM, max_dimension=DIM)
        vecs = _vectors(VECTORS, DIM)
        from omar_data import VectorRecord

        t0 = time.perf_counter()
        for i, v in enumerate(vecs):
            store.upsert(VectorRecord(
                id=f"v{i:05d}", namespace="ns", vector=tuple(v),
                metadata={"i": i},
            ))
        insert_s = time.perf_counter() - t0
        assert store.count(namespace="ns") == VECTORS

        # exact self-match must be rank 1 (accuracy at scale)
        lat = _latency(
            lambda: store.search(vecs[1234], k=10, namespace="ns"),
            rounds=100,
        )
        top = store.search(vecs[1234], k=5, namespace="ns")
        assert top[0].record.id == "v01234", top[0].record.id
        REPORT["vector_search"] = {
            "vectors": VECTORS,
            "dimension": DIM,
            "insert_seconds": round(insert_s, 4),
            "insert_per_second": round(VECTORS / insert_s, 1),
            "search_p50_ms": round(_pctl(lat, 50), 4),
            "search_p95_ms": round(_pctl(lat, 95), 4),
            "top1_is_exact_match": True,
        }
        assert _pctl(lat, 95) < 500.0
        eng.close()

    def test_vector_insert_throughput_batch(self, tmp_path):
        eng = make_engine(tmp_path, name="vecperf2.sqlite3")
        store = SqliteVectorStore(eng, dimension=DIM, max_dimension=DIM)
        vecs = _vectors(VECTORS, DIM, seed=999)
        from omar_data import VectorRecord

        recs = [
            VectorRecord(id=f"b{i:05d}", namespace="ns", vector=tuple(v))
            for i, v in enumerate(vecs)
        ]
        t0 = time.perf_counter()
        store.upsert_batch(recs)
        elapsed = time.perf_counter() - t0
        assert store.count(namespace="ns") == VECTORS
        REPORT["vector_batch_insert"] = {
            "vectors": VECTORS,
            "seconds": round(elapsed, 4),
            "vectors_per_second": round(VECTORS / elapsed, 1),
        }
        assert elapsed < 30.0
        eng.close()


class TestCachePerformance:
    def test_dense_cache_operations(self, tmp_path):
        from omar_ai.cache import CachePolicy

        # policy sized to hold the whole working set (the default
        # 512-entry LRU is asserted separately below)
        backend = MemoryCacheBackend(
            CachePolicy(max_entries=20_000, default_ttl_seconds=3600)
        )
        cache = DataCache(backend)
        n = 10_000
        vals = [{"i": i} for i in range(n)]
        t0 = time.perf_counter()
        for i in range(n):
            cache.put(f"k{i}", vals[i], namespace="finance")
        put_s = time.perf_counter() - t0

        hits = {"n": 0}

        def get():
            if cache.get("k5000", namespace="finance") is not None:
                hits["n"] += 1

        lat = _latency(get, rounds=1_000, warmup=50)
        # resident entry count from the snapshot
        size = cache.snapshot().get("size", 0)
        REPORT["cache"] = {
            "puts": n,
            "put_seconds": round(put_s, 4),
            "puts_per_second": round(n / put_s, 1),
            "get_p50_ms": round(_pctl(lat, 50), 5),
            "get_p95_ms": round(_pctl(lat, 95), 5),
            "resident_entries": size,
            "hit_rate_sample": round(hits["n"] / 1_000, 3),
        }
        # warmup (50) + measured rounds (1000) all hit
        assert hits["n"] >= 1_000
        assert put_s < 10.0

    def test_lru_cap_enforced_under_pressure(self):
        """Default policy (512 entries): dense writes never grow the
        cache without bound."""
        cache = DataCache(MemoryCacheBackend())
        for i in range(5_000):
            cache.put(f"k{i}", i, namespace="finance")
        snap = cache.snapshot()
        assert snap["size"] <= 512
        assert snap["evictions"] > 0


class TestStoragePerformance:
    def test_varied_size_files(self, tmp_path):
        s = FileStorageEngine(tmp_path / "perfstore")
        sizes = [1_024, 16_384, 262_144, 1_048_576]  # 1 KiB .. 1 MiB
        payload = {sz: os.urandom(sz) for sz in sizes}
        t0 = time.perf_counter()
        for sz in sizes:
            for i in range(10):
                s.put("finance", f"f{sz}-{i}", payload[sz])
        write_s = time.perf_counter() - t0

        t0 = time.perf_counter()
        for sz in sizes:
            for i in range(10):
                s.get("finance", f"f{sz}-{i}")
        read_s = time.perf_counter() - t0

        t0 = time.perf_counter()
        problems = s.verify("finance")
        verify_s = time.perf_counter() - t0
        assert problems == []

        stats = s.stats()
        logical = sum(sizes) * 10
        REPORT["storage"] = {
            "objects": stats.objects,
            "logical_bytes": logical,
            "stored_bytes": stats.total_bytes,
            "write_seconds": round(write_s, 4),
            "read_seconds": round(read_s, 4),
            "verify_seconds": round(verify_s, 4),
            "mib_per_second_write": round(
                (logical / (1024 * 1024)) / write_s, 2
            ),
        }
        assert stats.objects == 40
        assert stats.total_bytes >= logical  # includes sidecars
        s.close()


def test_emit_report():
    """Last test: print the measured report for capture."""
    REPORT["environment"] = _env()
    REPORT["note"] = (
        "all figures measured in this pytest run; ceilings in asserts "
        "are sanity bounds, not performance claims"
    )
    print("DATA_PERF_REPORT " + json.dumps(REPORT, sort_keys=True))
    assert REPORT, "measurements must exist"
