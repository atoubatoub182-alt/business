"""Group 32: performance measurement — batch throughput, concurrent
jobs, bounded memory (reservoir caps). Measurements printed for the
final report (environment: CPython 3.11, Linux sandbox, SQLite)."""

from __future__ import annotations

import threading
import time

from acquire_utils import equity, make_acquire_engine, quote_request
from omar_acquire.observability import AcquireMonitor
from omar_acquire.orchestration import AcquisitionRequest
from omar_acquire.types import DataCategory


class TestBatchThroughput:
    def test_batch_of_requests_bounded_time(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            # 200 distinct requests (force -> each fetches)
            reqs = []
            for i in range(200):
                r = quote_request(inst, force=True)
                r.query = {"n": str(i)}   # distinct dedup keys
                reqs.append(r)
            t0 = time.perf_counter()
            job = acq.engine.run(reqs, timeout_seconds=60.0)
            elapsed = time.perf_counter() - t0
            assert job.counts["completed"] == 200
            assert elapsed < 30.0, f"batch too slow: {elapsed:.2f}s"
            print(f"\nACQ_PERF batch200={elapsed:.3f}s "
                  f"({200 / elapsed:.0f} req/s)")
        finally:
            engine.stop()

    def test_single_request_latency_sane(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            latencies = []
            for _ in range(10):
                t0 = time.perf_counter()
                acq.engine.run([quote_request(inst, force=True)])
                latencies.append((time.perf_counter() - t0) * 1000)
            p50 = sorted(latencies)[5]
            print(f"\nACQ_PERF p50={p50:.2f}ms over 10 runs")
            assert p50 < 2000.0, f"p50 too slow: {p50:.1f}ms"
        finally:
            engine.stop()


class TestConcurrency:
    def test_concurrent_jobs_do_not_corrupt_state(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            results = []
            errors = []

            def worker(idx: int):
                try:
                    r = quote_request(inst, force=True)
                    r.query = {"w": str(idx)}
                    job = acq.engine.run([r])
                    results.append(job.status.value)
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [
                threading.Thread(target=worker, args=(i,))
                for i in range(8)
            ]
            t0 = time.perf_counter()
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            elapsed = time.perf_counter() - t0
            assert not errors, errors
            assert len(results) == 8
            assert all(s == "COMPLETED" for s in results)
            # store consistent: every job stored its record
            store = engine.get_service("acquisition.store")
            rows = store.records_by_category(DataCategory.MARKET_DATA)
            assert len(rows) >= 8
            print(f"\nACQ_PERF concurrent8={elapsed:.3f}s")
        finally:
            engine.stop()


class TestBoundedMemory:
    def test_latency_reservoir_capped(self):
        m = AcquireMonitor(history=50)
        for i in range(100_000):
            m.record_provider_call("p", latency_ms=float(i), ok=True)
        # internal reservoir stays bounded
        res = m._provider_latency["p"]
        assert len(res.samples) <= 512

    def test_job_history_capped(self):
        m = AcquireMonitor(history=50)
        for i in range(10_000):
            m.record_job({"job_id": f"j{i}"})
        assert len(m.snapshot()["jobs"]) <= 50

    def test_store_batch_insert_bounded(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            from datetime import datetime, timezone
            from decimal import Decimal

            store = engine.get_service("acquisition.store")
            inst = equity()
            t0 = time.perf_counter()
            from datetime import timedelta

            for i in range(500):
                store.upsert_price({
                    "instrument_id": inst.instrument_id,
                    "interval": "1h",
                    "ts": datetime(2026, 12, 18, tzinfo=timezone.utc)
                    + timedelta(minutes=i),
                    "open": Decimal("1"), "high": Decimal("2"),
                    "low": Decimal("0.5"),
                    "close": Decimal(str(100 + i)),
                    "volume": Decimal("10"),
                    "currency": "USD",
                    "provider_id": "perf",
                })
            elapsed = time.perf_counter() - t0
            rows = store.list_prices(
                instrument_id=inst.instrument_id, interval="1h",
            )
            assert len(rows) == 500
            print(f"\nACQ_PERF upsert500={elapsed:.3f}s "
                  f"({500 / elapsed:.0f} rows/s)")
            assert elapsed < 30.0
        finally:
            engine.stop()
