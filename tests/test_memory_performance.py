"""Performance: bounded batch ingest, retrieval, traversal, context,
concurrency — generous CI-safe ceilings, no invented measurements.

These tests assert *scalability properties* (completes within a
generous bound, respects limits, stays bounded in memory) rather
than tight wall-clock numbers; exact benchmark numbers belong in
docs/performance.md generated on real hardware.
"""

from __future__ import annotations

import threading
import time

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import RetrievalLimitError


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestBatchIngest:
    def test_200_records_ingest_fast(self, env):
        _, mod, ids = env
        payload = {"kind": "batch", "items": []}
        for i in range(200):
            payload["items"].append({
                "kind": "entity",
                "name": f"Bulk Co {i}",
                "entity_type": "company",
            })
        start = time.perf_counter()
        report = mod.ingest_knowledge(payload)
        elapsed = time.perf_counter() - start
        assert report.accepted + report.duplicates == 200
        assert elapsed < 30.0, f"batch ingest took {elapsed:.1f}s"

    def test_reingest_is_idempotent_and_fast(self, env):
        _, mod, ids = env
        payload = {"kind": "batch", "items": [
            {"kind": "entity", "name": f"Idem Co {i}",
             "entity_type": "company"} for i in range(100)]}
        mod.ingest_knowledge(payload)
        start = time.perf_counter()
        report = mod.ingest_knowledge(payload)
        elapsed = time.perf_counter() - start
        assert report.duplicates == 100
        assert report.accepted == 0
        assert elapsed < 30.0

    def test_batch_does_not_load_whole_db(self, env):
        """Ingest of N records must not scale past the batch: each
        record is written individually with bounded lookups."""
        _, mod, ids = env
        payload = {"kind": "batch", "items": [
            {"kind": "entity", "name": f"Scale Co {i}",
             "entity_type": "company"} for i in range(50)]}
        start = time.perf_counter()
        mod.ingest_knowledge(payload)
        first = time.perf_counter() - start
        payload2 = {"kind": "batch", "items": [
            {"kind": "entity", "name": f"Scale Co {i + 50}",
             "entity_type": "company"} for i in range(50)]}
        start = time.perf_counter()
        mod.ingest_knowledge(payload2)
        second = time.perf_counter() - start
        # second batch of equal size costs the same order of
        # magnitude (no super-linear growth from table size)
        assert second < max(first * 8, 10.0)


class TestEntityResolutionPerf:
    def test_resolution_scales_with_candidates(self, env):
        _, mod, ids = env
        for i in range(150):
            mod.create_entity("company", f"Resolve Co {i}")
        start = time.perf_counter()
        for i in range(50):
            mod.resolve_entity(f"Resolve Co {i}", entity_type=
                               "company")
        elapsed = time.perf_counter() - start
        assert elapsed < 30.0, f"50 resolutions took {elapsed:.1f}s"


class TestRetrievalPerf:
    def test_repeated_queries_bounded(self, env):
        _, mod, ids = env
        for i in range(100):
            mod.record_fact(ids["apple"], f"perf.p{i}", str(i))
        start = time.perf_counter()
        for _ in range(50):
            res = mod.retrieval.search(None,
                                       subject_id=ids["apple"],
                                       limit=20)
            assert len(res.items) <= 20
        elapsed = time.perf_counter() - start
        assert elapsed < 30.0

    def test_pagination_stays_bounded(self, env):
        _, mod, ids = env
        for i in range(60):
            mod.record_fact(ids["apple"], f"page.p{i}", str(i))
        # deep page still answers (offset bound by MAX_PAGE policy)
        start = time.perf_counter()
        try:
            res = mod.retrieval.search(None,
                                       subject_id=ids["apple"],
                                       limit=10, offset=50)
            assert len(res.items) <= 10
        except RetrievalLimitError:
            pass   # bounded refusal is also acceptable
        elapsed = time.perf_counter() - start
        assert elapsed < 10.0


class TestTraversalPerf:
    def test_wide_graph_bounded(self, env):
        _, mod, ids = env
        hub = ids["apple"]
        for i in range(300):
            e, _ = mod.create_entity("company", f"Leaf {i}")
            mod.graph.link(hub, e.entity_id, "RELATED_TO")
        start = time.perf_counter()
        t = mod.graph.traverse(hub, max_depth=3, limit=50)
        elapsed = time.perf_counter() - start
        assert t["node_count"] <= 51
        assert t["truncated"] is True
        assert elapsed < 15.0

    def test_deep_chain_bounded(self, env):
        _, mod, ids = env
        prev = ids["apple"]
        for i in range(200):
            e, _ = mod.create_entity("company", f"Deep {i}")
            mod.graph.link(prev, e.entity_id, "RELATED_TO")
            prev = e.entity_id
        start = time.perf_counter()
        t = mod.graph.traverse(ids["apple"], max_depth=6)
        elapsed = time.perf_counter() - start
        assert t["node_count"] <= 7      # depth-bounded
        assert elapsed < 15.0


class TestContextPerf:
    def test_assembly_bounded_with_many_facts(self, env):
        _, mod, ids = env
        for i in range(200):
            mod.record_fact(ids["apple"], f"ctx.p{i}", str(i),
                            evidence_refs=[{"evidence_id":
                                            f"ev-{i}"}])
        start = time.perf_counter()
        b = mod.context_assembly.assemble(
            "Apple context", entity_ids=[ids["apple"]],
            budget_tokens=4000)
        elapsed = time.perf_counter() - start
        assert elapsed < 15.0
        # budget respected: estimated tokens near the cap
        assert b.estimated_tokens <= 4000 * 1.5
        # and omissions (if any) are reported, not silent
        if b.omitted:
            assert b.warnings


class TestConcurrency:
    def test_concurrent_reads(self, env):
        _, mod, ids = env
        for i in range(50):
            mod.record_fact(ids["apple"], f"cc.p{i}", str(i))
        errors: list[BaseException] = []
        results: list[int] = []

        def reader():
            try:
                res = mod.retrieval.search(None,
                                           subject_id=ids["apple"],
                                           limit=10)
                results.append(len(res.items))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=reader)
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        assert errors == []
        assert len(results) == 8

    def test_reads_during_writes(self, env):
        _, mod, ids = env
        errors: list[BaseException] = []
        stop_flag = threading.Event()

        def writer():
            try:
                i = 0
                while not stop_flag.is_set() and i < 40:
                    mod.record_fact(ids["apple"], f"wr.p{i}",
                                    str(i))
                    i += 1
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        def reader():
            try:
                for _ in range(40):
                    mod.facts.search(subject_id=ids["apple"],
                                     limit=20)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        tw = threading.Thread(target=writer)
        tr = threading.Thread(target=reader)
        tw.start()
        tr.start()
        tw.join(timeout=60)
        stop_flag.set()
        tr.join(timeout=60)
        assert errors == []


class TestMemoryBounded:
    def test_counters_are_bounded(self, env):
        """In-memory buffers (patterns, gaps, attempts, assertions)
        stay capped — no unbounded growth."""
        _, mod, ids = env
        for i in range(600):
            mod.learning.record_pattern(f"recurring:{i % 7}")
        stats = mod.learning.stats()
        assert stats["patterns_total"] <= 500

        for i in range(700):
            mod.learning.record_extraction_attempt(
                success=bool(i % 2), source="flood")
        stats = mod.learning.stats()
        assert stats["extraction_attempts"] <= 500

    def test_search_results_page_not_dump(self, env):
        _, mod, ids = env
        for i in range(300):
            mod.record_fact(ids["apple"], f"dump.p{i}", str(i))
        res = mod.retrieval.search(None, subject_id=ids["apple"],
                                   limit=25)
        assert len(res.items) <= 25
        assert res.total_candidates >= 25
