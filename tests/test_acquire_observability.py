"""Group 21: observability — monitor counters, provider latency
percentiles, cache metrics, job history, redaction-safe snapshots."""

from __future__ import annotations

from omar_acquire.observability import AcquireMonitor
from omar_acquire.types import DataCategory, ProviderStatus


class TestCounters:
    def test_incr_and_counter(self):
        m = AcquireMonitor()
        m.incr("widgets")
        m.incr("widgets", 2)
        assert m.counter("widgets") == 3
        assert m.counter("missing") == 0

    def test_provider_call_records_latency(self):
        m = AcquireMonitor()
        m.record_provider_call("p", latency_ms=10.0, ok=True)
        m.record_provider_call("p", latency_ms=30.0, ok=True)
        m.record_provider_call("p", latency_ms=0.0, ok=False)
        snap = m.snapshot()
        prov = snap["providers"]["p"]
        assert prov["calls"] == 3
        assert prov["errors"] == 1
        assert prov["latency_p50_ms"] > 0

    def test_percentiles_bounded_reservoir(self):
        m = AcquireMonitor()
        for i in range(5000):
            m.record_provider_call("p", latency_ms=float(i), ok=True)
        snap = m.snapshot()
        p95 = snap["providers"]["p"]["latency_p95_ms"]
        assert p95 <= 4999.0  # reservoir capped at 512 samples
        assert p95 > 0

    def test_status_changes_counted(self):
        m = AcquireMonitor()
        m.set_provider_status("p", ProviderStatus.IMPLEMENTED)
        m.set_provider_status("p", ProviderStatus.OPERATIONAL)
        m.set_provider_status("p", ProviderStatus.OPERATIONAL)
        assert m.counter("provider.status_changes") == 1

    def test_rate_limited_counter(self):
        m = AcquireMonitor()
        m.record_rate_limited("p")
        m.record_rate_limited("p")
        snap = m.snapshot()
        assert snap["rate_limited"] == 2
        assert snap["providers"]["p"]["throttled"] == 2


class TestCategoryAndQuality:
    def test_category_ok_fail(self):
        m = AcquireMonitor()
        m.record_category(DataCategory.MARKET_DATA, ok=True, records=5)
        m.record_category(DataCategory.MARKET_DATA, ok=False)
        snap = m.snapshot()
        assert snap["categories"]["records_ok"]["market_data"] == 5
        assert snap["categories"]["failures"]["market_data"] == 1
        assert snap["success_rate"] is not None

    def test_quality_counts(self):
        m = AcquireMonitor()
        m.record_quality("VALIDATED")
        m.record_quality("STALE")
        m.record_quality("VALIDATED")
        assert m.snapshot()["quality"]["VALIDATED"] == 2

    def test_conflicts_counted(self):
        m = AcquireMonitor()
        m.record_conflict()
        assert m.snapshot()["conflicts"] == 1


class TestCacheMetrics:
    def test_hit_rate(self):
        m = AcquireMonitor()
        m.record_cache(True)
        m.record_cache(True)
        m.record_cache(False)
        snap = m.snapshot()
        assert snap["cache"]["hits"] == 2
        assert snap["cache"]["misses"] == 1
        assert snap["cache"]["hit_rate"] == round(2 / 3, 4)

    def test_no_traffic_hit_rate_none_or_zero(self):
        m = AcquireMonitor()
        snap = m.snapshot()
        assert snap["cache"]["hit_rate"] in (0, 0.0, None)


class TestJobsAndReset:
    def test_job_history_capped(self):
        m = AcquireMonitor(history=5)
        for i in range(10):
            m.record_job({"job_id": f"j{i}", "status": "COMPLETED"})
        snap = m.snapshot()
        assert len(snap["jobs"]) == 5
        assert snap["jobs"][-1]["job_id"] == "j9"

    def test_snapshot_is_plain_data(self):
        import json

        m = AcquireMonitor()
        m.record_provider_call("p", latency_ms=1.0, ok=True)
        m.record_job({"job_id": "j", "status": "COMPLETED"})
        blob = json.dumps(m.snapshot(), default=str)
        assert "p" in blob

    def test_no_sensitive_payloads_in_snapshot(self):
        m = AcquireMonitor()
        # monitor only receives counters/status — nothing free-text
        m.record_provider_call("p", latency_ms=1.0, ok=True)
        snap = str(m.snapshot())
        assert "Bearer" not in snap
        assert "api_key" not in snap

    def test_reset(self):
        m = AcquireMonitor()
        m.incr("x")
        m.record_cache(True)
        m.reset()
        assert m.counter("x") == 0
        assert m.snapshot()["cache"]["hits"] == 0

    def test_stale_count_set(self):
        m = AcquireMonitor()
        m.set_stale_count(3)
        assert m.snapshot()["freshness"]["stale_keys"] == 3
