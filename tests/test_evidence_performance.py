"""Reliability & performance: bounded memory, repeated work, speed."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from evidence_utils import close, make_evidence_engine

from omar_evidence import EvidenceType

UTC = timezone.utc
BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _seed(mod, n: int) -> None:
    for i in range(n):
        mod.record_evidence(
            evidence_type=EvidenceType.MARKET_OBSERVATION,
            source_id="aggregator",
            payload={"close": str(100 + (i % 7)),
                     "ts": f"2026-12-{(i % 28) + 1:02d}T21:00:00+00:00",
                     "interval": "1d", "adjusted": False},
            acquired_at=BASE + timedelta(minutes=i),
            published_at=BASE + timedelta(minutes=i),
            instrument_id=f"equity:NASDAQ:S{i % 50}",
            currency="USD",
            subject=f"equity:NASDAQ:S{i % 50}",
            metric="close", value=str(100 + (i % 7)),
            period=f"2026-12-{(i % 28) + 1:02d}",
        )


def test_bulk_evidence_ingest_performance(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        started = time.perf_counter()
        _seed(mod, 500)
        elapsed = time.perf_counter() - started
        assert mod.health().details["evidence_records"] == 500
        # generous guard: 500 records must persist well under 10s
        assert elapsed < 10.0, f"ingest took {elapsed:.2f}s"
        print(f"EV_PERF ingest500={elapsed:.3f}s "
              f"({500 / elapsed:.0f} rec/s)")
    finally:
        close(engine)


def test_repeated_verification_is_idempotent(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        from evidence_utils import market_evidence, quote_claim, ts
        market_evidence(mod, close="100.00")
        claim = quote_claim(mod)
        first = mod.verify_claim(claim, as_of=ts(0))
        second = mod.verify_claim(claim, as_of=ts(0))
        # same as_of + same state → same assessment id (deterministic)
        assert first.assessment_id == second.assessment_id
        assert first.status == second.status
        # a second identical run adds no duplicate assessment row
        store = mod.verifier._store
        assert len(store.assessments_for(claim.claim_id)) == 1
    finally:
        close(engine)


def test_bounded_history_and_latency_buffers(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        from evidence_utils import market_evidence, quote_claim, ts
        monitor = mod.monitor
        # write far more history than the deque holds
        for i in range(300):
            monitor.record_verification(
                claim_id=f"c{i}", status="supported",
                duration_ms=float(i))
        snap = monitor.snapshot()
        assert snap["history_size"] <= 200  # deque maxlen
        assert len(snap["history"]) <= 50   # snapshot window
        assert snap["latency_p50_ms"] is not None
        # latency reservoir bounded
        assert len(monitor._latency) <= 512
        market_evidence(mod, close="100.00")
        claim = quote_claim(mod)
        mod.verify_claim(claim, as_of=ts(0))
        snap2 = monitor.snapshot()
        assert snap2["counters"]["verifications"] == 301
        assert snap2["verifications_by_status"]["supported"] == 301
    finally:
        close(engine)


def test_bounded_traversal_large_graph(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.sources.register("hub")
        # star topology: hub → 300 leaves
        for i in range(300):
            mod.graph.link("hub", f"leaf:{i}", "related_to")
        started = time.perf_counter()
        result = mod.graph.traverse("hub", direction="out",
                                    max_depth=3, limit=500)
        elapsed = time.perf_counter() - started
        assert result["node_count"] <= 500  # node cap respected
        assert elapsed < 5.0
        print(f"EV_PERF traverse300={elapsed * 1000:.1f}ms "
              f"nodes={result['node_count']}")
        # repeated integrity check stays fast
        started = time.perf_counter()
        check = mod.graph.integrity_check()
        assert check["ok"] is True
        assert (time.perf_counter() - started) < 5.0
    finally:
        close(engine)


def test_as_of_query_performance(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        _seed(mod, 400)
        started = time.perf_counter()
        rows = mod.temporal.as_of(datetime(2026, 12, 15, tzinfo=UTC))
        elapsed = time.perf_counter() - started
        assert elapsed < 2.0
        assert all(r.published_at <= datetime(2026, 12, 15, tzinfo=UTC)
                   for r in rows)
        print(f"EV_PERF asof400={elapsed * 1000:.1f}ms "
              f"rows={len(rows)}")
    finally:
        close(engine)


def test_monitor_snapshot_has_no_payloads(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        from evidence_utils import market_evidence, quote_claim, ts
        market_evidence(mod, close="100.00")
        claim = quote_claim(mod)
        mod.verify_claim(claim, as_of=ts(0))
        snap = mod.monitor.snapshot()
        blob = repr(snap)
        # counts/statuses only — no close prices or payload text
        assert '"close"' not in blob
        assert "100.00" not in blob
    finally:
        close(engine)


def test_concurrent_evidence_recording(tmp_path):
    """Thread-safe recording under bounded concurrency."""
    import threading

    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        errors: list[BaseException] = []
        barrier = threading.Barrier(6)

        def worker(idx: int) -> None:
            try:
                barrier.wait(timeout=5)
                for i in range(20):
                    mod.record_evidence(
                        evidence_type=EvidenceType.NEWS_METADATA,
                        source_id=f"wire_{idx}",
                        payload={"headline": f"story {idx}-{i}"},
                        acquired_at=BASE + timedelta(minutes=idx * 20 + i),
                        published_at=BASE + timedelta(minutes=idx * 20 + i),
                        subject=f"wire_{idx}",
                        metric="headline", value=f"story {idx}-{i}",
                        period="2026-12-01",
                    )
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert errors == []
        assert mod.health().details["evidence_records"] == 120
    finally:
        close(engine)


def test_large_claim_collection_queries(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        for i in range(300):
            mod.claims.create(
                text=f"claim {i}", category="market_data",
                subject=f"equity:NASDAQ:S{i % 40}",
                predicate="close", value=str(100 + i % 9))
        started = time.perf_counter()
        rows = mod.verifier._store.list_claims(limit=500)
        elapsed = time.perf_counter() - started
        assert len(rows) == 300
        assert elapsed < 2.0
        filtered = mod.verifier._store.list_claims(
            subject="equity:NASDAQ:S7")
        assert filtered and all(
            c.subject == "equity:NASDAQ:S7" for c in filtered)
        print(f"EV_PERF claims300_query={elapsed * 1000:.1f}ms")
    finally:
        close(engine)
