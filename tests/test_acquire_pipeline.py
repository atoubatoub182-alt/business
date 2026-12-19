"""Group 23: the 14-stage pipeline end-to-end — request → provider
selection → capability → validation → rate-limit → acquire → raw
validation → normalize → quality → provenance → dedup/conflict →
persist → events → report, with correlation ids throughout."""

from __future__ import annotations

from acquire_utils import (  # noqa: E402
    equity,
    make_acquire_engine,
    quote_request,
)
from omar_acquire.types import DataCategory, JobStatus, QualityStatus


class TestHappyPath:
    def test_full_pipeline_completes(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            job = acq.engine.run(
                [quote_request(inst)],
                correlation_id="corr-pipeline-1",
            )
            assert job.status is JobStatus.COMPLETED
            oc = job.outcomes[0]
            assert oc.ok
            assert oc.provider_id == "mock"
            assert oc.stored == 1
            assert oc.quality == QualityStatus.VALIDATED.value
            assert oc.attempts == 1
            assert oc.latency_ms >= 0
        finally:
            engine.stop()

    def test_report_carries_correlation_id(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            job = acq.engine.run(
                [quote_request(inst)], correlation_id="corr-xyz"
            )
            d = job.as_dict()
            assert d["correlation_id"] == "corr-xyz"
            assert d["job_id"].startswith("job-")
        finally:
            engine.stop()

    def test_records_normalized_and_persisted(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            job = acq.engine.run([quote_request(inst)])
            oc = job.outcomes[0]
            rec = oc.records[0]
            assert rec["instrument_id"] == inst.instrument_id
            assert rec["provider_id"] == "mock"
            assert rec["price"] is not None
            assert rec["ts"] is not None
            store = engine.get_service("acquisition.store")
            rows = store.records_by_category(DataCategory.MARKET_DATA)
            assert len(rows) >= 1
        finally:
            engine.stop()

    def test_provenance_recorded(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            job = acq.engine.run([quote_request(inst)])
            oc = job.outcomes[0]
            assert oc.provenance, "provenance must be attached"
            assert oc.provenance[0]["version"] >= 1
        finally:
            engine.stop()

    def test_freshness_recorded_after_success(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.engine.run([quote_request(inst)])
            keys = [
                k for k, _ in [(s, None) for s in []]
            ]
            snap = acq.freshness.snapshot()
            assert snap, "freshness state must exist after success"
        finally:
            engine.stop()

    def test_cache_written(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.engine.run([quote_request(inst)])
            m = acq.metrics()
            assert m["cache"]["misses"] >= 1  # first fetch = miss
        finally:
            engine.stop()


class TestStageGates:
    def test_no_provider_for_capability_fails_cleanly(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            inst = equity()
            acq.instruments.register(inst)
            job = acq.engine.run([quote_request(inst, provider_id="")])
            assert job.status is JobStatus.FAILED
            oc = job.outcomes[0]
            assert oc.error_code == "PROVIDER_NOT_FOUND"
        finally:
            engine.stop()

    def test_pinned_provider_capability_checked(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            # pin worldbank (macro only) for market data -> capability
            job = acq.engine.run(
                [quote_request(inst, provider_id="worldbank")]
            )
            oc = job.outcomes[0]
            assert oc.status is JobStatus.FAILED
            assert oc.error_code in (
                "PROVIDER_CAPABILITY", "PROVIDER_UNAVAILABLE",
            )
        finally:
            engine.stop()

    def test_missing_instrument_validation(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            from omar_acquire.orchestration import AcquisitionRequest

            job = acq.engine.run([
                AcquisitionRequest(
                    category=DataCategory.MARKET_DATA,
                    instrument=None, provider_id="mock",
                )
            ])
            assert job.outcomes[0].error_code in (
                "REQUEST_VALIDATION", "VALIDATION",
            ) or "instrument" in job.outcomes[0].error.lower()
        finally:
            engine.stop()

    def test_macro_requires_indicator(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            from omar_acquire.orchestration import AcquisitionRequest

            job = acq.engine.run([
                AcquisitionRequest(
                    category=DataCategory.MACRO, provider_id="mock",
                )
            ])
            assert job.status is JobStatus.FAILED
            assert "indicator" in job.outcomes[0].error.lower()
        finally:
            engine.stop()

    def test_date_order_validation(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            from omar_acquire.orchestration import AcquisitionRequest

            inst = equity()
            job = acq.engine.run([
                AcquisitionRequest(
                    category=DataCategory.MARKET_DATA,
                    instrument=inst, provider_id="mock",
                    start="2026-12-20", end="2026-12-01",
                )
            ])
            assert job.status is JobStatus.FAILED
        finally:
            engine.stop()


class TestBatchJobs:
    def test_multiple_requests_isolated(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            from omar_acquire.orchestration import AcquisitionRequest

            job = acq.engine.run([
                quote_request(inst),
                AcquisitionRequest(
                    category=DataCategory.NEWS,
                    provider_id="mock", force=True,
                    query={"q": "tech"},
                ),
            ], correlation_id="batch-1")
            assert job.counts["total"] == 2
            assert job.counts["completed"] == 2
            assert job.status is JobStatus.COMPLETED
        finally:
            engine.stop()

    def test_report_counts_summarize(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            job = acq.engine.run([quote_request(inst)])
            d = job.as_dict()
            assert d["counts"]["records"] == len(job.outcomes[0].records)
            assert isinstance(d["outcomes"], list)
        finally:
            engine.stop()
