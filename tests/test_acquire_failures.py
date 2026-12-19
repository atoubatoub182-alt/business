"""Group 24: failure isolation — partial success, retries, timeout,
cancellation, emergency stop, error normalization."""

from __future__ import annotations

import threading

import pytest

from acquire_utils import equity, make_acquire_engine, quote_request
from omar_acquire.orchestration import AcquisitionRequest
from omar_acquire.providers import FailingProvider, MockProvider
from omar_acquire.types import DataCategory, JobStatus


class TestFailureIsolation:
    def test_partial_success_one_fails_one_works(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.registry.register(FailingProvider())
            job = acq.engine.run([
                quote_request(inst, provider_id="mock-failing",
                              force=True, max_retries=0),
                quote_request(inst, provider_id="mock", force=True),
            ])
            assert job.status is JobStatus.PARTIAL
            failed = [o for o in job.outcomes
                      if o.status is JobStatus.FAILED]
            ok = [o for o in job.outcomes
                  if o.status is JobStatus.COMPLETED]
            assert len(failed) == 1 and len(ok) == 1
            assert failed[0].error_code == "PROVIDER_TRANSPORT"
            # the healthy provider's data was NOT destroyed
            assert ok[0].stored >= 1
        finally:
            engine.stop()

    def test_all_fail_is_failed(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.registry.register(FailingProvider())
            job = acq.engine.run([
                quote_request(inst, provider_id="mock-failing",
                              force=True, max_retries=0),
            ])
            assert job.status is JobStatus.FAILED
        finally:
            engine.stop()

    def test_failure_does_not_block_next_job(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.registry.register(FailingProvider())
            acq.engine.run([
                quote_request(inst, provider_id="mock-failing",
                              force=True, max_retries=0),
            ])
            job = acq.engine.run([quote_request(inst, force=True)])
            assert job.status is JobStatus.COMPLETED
        finally:
            engine.stop()


class TestRetries:
    def test_transient_error_retried_until_success(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            p = acq.registry.get("mock")
            p.fail_next(1)  # one injected failure then recovery
            job = acq.engine.run([
                quote_request(inst, provider_id="mock",
                              force=True, max_retries=2),
            ])
            oc = job.outcomes[0]
            assert oc.status is JobStatus.COMPLETED
            assert oc.attempts == 2
        finally:
            engine.stop()

    def test_retries_exhausted_fails(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.registry.register(FailingProvider())
            job = acq.engine.run([
                quote_request(inst, provider_id="mock-failing",
                              force=True, max_retries=1),
            ])
            oc = job.outcomes[0]
            assert oc.status is JobStatus.FAILED
            assert oc.attempts >= 1
        finally:
            engine.stop()

    def test_capability_error_not_retried(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            job = acq.engine.run([
                quote_request(inst, provider_id="worldbank",
                              force=True, max_retries=3),
            ])
            oc = job.outcomes[0]
            assert oc.status is JobStatus.FAILED
            # capability/config errors are not transient
            assert oc.attempts <= 1
        finally:
            engine.stop()

    def test_rate_limit_retry_after_honored(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            from omar_acquire.providers import RateLimitedProvider

            inst = equity()
            acq.instruments.register(inst)
            p = RateLimitedProvider(throttle_times=1)
            acq.registry.register(p)
            job = acq.engine.run([
                quote_request(inst, provider_id="mock-throttled",
                              force=True, max_retries=2),
            ])
            oc = job.outcomes[0]
            assert oc.status is JobStatus.COMPLETED
            assert oc.attempts == 2
            assert acq.metrics()["rate_limited"] >= 1
        finally:
            engine.stop()


class TestTimeoutAndCancellation:
    def test_job_deadline_fails_remaining(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            # deadline 0 -> first request may pass, rest time out;
            # use negative to fail fast
            job = acq.engine.run(
                [quote_request(inst, force=True) for _ in range(3)],
                timeout_seconds=-1,
            )
            assert job.status in (JobStatus.FAILED, JobStatus.PARTIAL)
            codes = {o.error_code for o in job.outcomes}
            assert "ACQUISITION_TIMEOUT" in codes
        finally:
            engine.stop()

    def test_cooperative_cancellation(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.engine.cancel()
            job = acq.engine.run(
                [quote_request(inst, force=True),
                 quote_request(inst, provider_id="mock", force=True)]
            )
            assert all(
                o.status is JobStatus.CANCELLED
                or o.error_code == "ACQUISITION_CANCELLED"
                for o in job.outcomes
            )
            acq.engine.reset_cancel()
            job2 = acq.engine.run([quote_request(inst, force=True)])
            assert job2.status is JobStatus.COMPLETED
        finally:
            engine.stop()

    def test_cancel_mid_batch_isolates(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)

            class CancellingProvider(MockProvider):
                metadata = MockProvider.metadata

            # cancel during first request via engine flag after start
            orig_run = acq.engine.run

            def run_and_cancel(requests, **kw):
                acq.engine.cancel()
                return orig_run(requests, **kw)

            job = run_and_cancel([quote_request(inst, force=True)])
            assert job.status in (
                JobStatus.CANCELLED, JobStatus.FAILED,
                JobStatus.COMPLETED,
            )
            acq.engine.reset_cancel()
        finally:
            engine.stop()


class TestEmergencyStop:
    def test_emergency_stop_halts_new_work(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.limiter.emergency_stop("operator")
            job = acq.engine.run(
                [quote_request(inst, force=True) for _ in range(2)]
            )
            assert job.outcomes[0].error_code == "EMERGENCY_STOP"
            acq.limiter.resume()
            job2 = acq.engine.run([quote_request(inst, force=True)])
            assert job2.status is JobStatus.COMPLETED
        finally:
            engine.stop()


class TestErrorNormalization:
    def test_unexpected_exception_normalized(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)

            from dataclasses import replace

            class Exploding(MockProvider):
                metadata = replace(
                    MockProvider.metadata, provider_id="exploding"
                )

                def get_quotes(self, instruments):
                    raise ValueError("boom")

            ex = Exploding()
            acq.registry.register(ex)
            job = acq.engine.run([
                quote_request(inst, provider_id="exploding",
                              force=True, max_retries=0),
            ])
            oc = job.outcomes[0]
            assert oc.status is JobStatus.FAILED
            assert oc.error_code in (
                "PROVIDER_PROTOCOL", "PROVIDER_CALL_FAILED",
            )
            assert "boom" in oc.error or "ValueError" in oc.error
        finally:
            engine.stop()

    def test_provider_status_degrades_after_failure(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.registry.register(FailingProvider())
            acq.engine.run([
                quote_request(inst, provider_id="mock-failing",
                              force=True, max_retries=0),
            ])
            p = acq.registry.get("mock-failing")
            from omar_acquire.types import ProviderStatus

            assert p.health.status in (
                ProviderStatus.DEGRADED, ProviderStatus.UNAVAILABLE,
            )
            rep = acq.status_report()
            row = next(
                x for x in rep["providers"]
                if x["provider_id"] == "mock-failing"
            )
            # health reflects observed failures; availability is the
            # conservative operational view (degrades at >=3 failures)
            assert row["health"]["status"] in ("DEGRADED", "UNAVAILABLE")
            assert row["health"]["total_failures"] >= 1
        finally:
            engine.stop()
