"""Group 25: deduplication, idempotency, cache-awareness — in-job
dedup, idempotency-key replay, freshness-gated cache hits, force."""

from __future__ import annotations

from acquire_utils import equity, make_acquire_engine, quote_request
from omar_acquire.orchestration import AcquisitionRequest
from omar_acquire.types import DataCategory, JobStatus


class TestInJobDedup:
    def test_duplicate_requests_deduplicated(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            reqs = [quote_request(inst, force=False),
                    quote_request(inst, force=False)]
            job = acq.engine.run(reqs)
            assert job.counts["completed"] == 2
            dups = [o for o in job.outcomes if o.duplicates]
            assert len(dups) == 1
            assert "duplicate" in dups[0].error.lower()
        finally:
            engine.stop()

    def test_distinct_requests_all_run(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            job = acq.engine.run([
                quote_request(inst, force=True),
                AcquisitionRequest(
                    category=DataCategory.NEWS, provider_id="mock",
                    force=True,
                ),
            ])
            assert job.counts["total"] == 2
            assert job.counts["completed"] == 2
        finally:
            engine.stop()


class TestIdempotencyKey:
    def test_replay_returns_prior_counts_without_refetch(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            p = acq.registry.get("mock")
            calls_before = len(p.calls)
            job1 = acq.engine.run(
                [quote_request(inst, force=True)],
                idempotency_key="batch-42",
            )
            calls_after = len(p.calls)
            assert job1.status is JobStatus.COMPLETED
            job2 = acq.engine.run(
                [quote_request(inst, force=True)],
                idempotency_key="batch-42",
            )
            assert job2.status is JobStatus.COMPLETED
            assert job2.replayed_counts is not None
            assert job2.replayed_counts["records"] == (
                job1.counts["records"]
            )
            # no provider refetch on replay
            assert len(p.calls) == calls_after
            assert calls_after > calls_before
        finally:
            engine.stop()

    def test_force_bypasses_idempotency(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.engine.run(
                [quote_request(inst, force=True)],
                idempotency_key="k1",
            )
            job2 = acq.engine.run(
                [quote_request(inst, force=True)],
                idempotency_key="k1", force=True,
            )
            assert job2.replayed_counts is None
            assert job2.status is JobStatus.COMPLETED
        finally:
            engine.stop()

    def test_different_keys_both_run(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.engine.run([quote_request(inst, force=True)],
                           idempotency_key="a")
            job = acq.engine.run(
                [quote_request(inst, force=True)], idempotency_key="b"
            )
            assert job.replayed_counts is None
        finally:
            engine.stop()


class TestFreshnessGate:
    def test_second_request_served_from_cache(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            p = acq.registry.get("mock")
            acq.engine.run([quote_request(inst, force=False)])
            calls = len(p.calls)
            job2 = acq.engine.run(
                [quote_request(inst, force=False)]
            )
            oc = job2.outcomes[0]
            assert oc.from_cache is True
            assert oc.status is JobStatus.COMPLETED
            assert len(p.calls) == calls  # provider not hit again
            assert acq.metrics()["cache"]["hits"] >= 1
        finally:
            engine.stop()

    def test_force_bypasses_freshness_and_cache(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            p = acq.registry.get("mock")
            acq.engine.run([quote_request(inst, force=False)])
            calls = len(p.calls)
            job = acq.engine.run([quote_request(inst, force=True)])
            assert job.outcomes[0].from_cache is False
            assert len(p.calls) > calls
        finally:
            engine.stop()

    def test_use_cache_false_always_fetches(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            p = acq.registry.get("mock")
            acq.engine.run([quote_request(inst, force=False)])
            calls = len(p.calls)
            req = quote_request(inst, force=False)
            req.use_cache = False
            job = acq.engine.run([req])
            assert job.outcomes[0].from_cache is False
            assert len(p.calls) > calls
        finally:
            engine.stop()


class TestStoreLevelDedup:
    def test_identical_record_not_double_stored(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            store = engine.get_service("acquisition.store")
            # force fetch twice: content hash identical -> one row
            # (mock timestamps advance, so compare store-level dedup)
            acq.engine.run([quote_request(inst, force=True)])
            before = len(store.records_by_category(
                DataCategory.MARKET_DATA
            ))
            w, _ = store.save_record(
                category=DataCategory.MARKET_DATA,
                record_key="dup-key",
                entity_id="x",
                payload={"close": "1"},
                provider_id="mock",
            )
            w2, _ = store.save_record(
                category=DataCategory.MARKET_DATA,
                record_key="dup-key",
                entity_id="x",
                payload={"close": "1"},
                provider_id="mock",
            )
            assert w is True and w2 is False
            after = len(store.records_by_category(
                DataCategory.MARKET_DATA
            ))
            assert after == before + 1
        finally:
            engine.stop()
