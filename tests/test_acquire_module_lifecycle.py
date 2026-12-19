"""Group 28: DataAcquisitionModule lifecycle — services, hooks, health,
restart re-entrancy, shutdown cleanup."""

from __future__ import annotations

from acquire_utils import equity, make_acquire_engine, quote_request
from omar_core import HealthStatus, ModuleState


class TestServices:
    def test_core_services_registered(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            for name in (
                "acquisition.engine", "acquisition.registry",
                "acquisition.factory", "acquisition.instruments",
                "acquisition.monitor", "acquisition.freshness",
                "acquisition.limiter", "acquisition.store",
                "acquisition.provenance",
            ):
                assert engine.get_service(name) is not None, name
        finally:
            engine.stop()

    def test_ownership_enforced(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            names = engine.registry.names(owner="data.acquisition")
            assert "acquisition.engine" in names
            # data module services are not owned by acquisition
            assert "data.database" not in names
        finally:
            engine.stop()

    def test_module_info(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        info = engine.module_info("data.acquisition")
        assert info is not None
        assert info.id == "data.acquisition"
        assert info.state is ModuleState.ACTIVE
        assert info.version == "1.4.0"


class TestLifecycle:
    def test_hooks_emit_events(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            seen = []
            for topic in (
                "acquisition.module.suspended",
                "acquisition.module.resumed",
                "acquisition.module.stopped",
            ):
                engine.events.subscribe(
                    topic, lambda ev, t=topic: seen.append(t)
                )
            acq.suspend("maintenance")
            acq.resume()
            acq.shutdown("test")
            assert seen == [
                "acquisition.module.suspended",
                "acquisition.module.resumed",
                "acquisition.module.stopped",
            ]
            assert acq.health().status is HealthStatus.STOPPED
        finally:
            engine.stop()

    def test_health_details(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            h = acq.health()
            assert h.status is HealthStatus.OK
            assert "providers" in h.details
            assert "mock" in h.details["providers"]
            # adapters exist but are NOT claimed operational
            assert h.details["providers"]["frankfurter"] == "IMPLEMENTED"
            assert h.details["providers"]["mock"] == "OPERATIONAL" or (
                h.details["providers"]["mock"] == "IMPLEMENTED"
            )
        finally:
            engine.stop()

    def test_health_after_stop(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        acq.shutdown("done")
        assert acq.health().status is HealthStatus.STOPPED
        engine.stop()

    def test_restart_reentrant(self, tmp_path):
        engine, acq, data = make_acquire_engine(
            tmp_path, start=False
        )
        engine.start()
        inst = acq.instruments.resolve("AAPL")
        acq.engine.run([__import__(
            "acquire_utils", fromlist=["quote_request"]
        ).quote_request(inst, force=True)])
        engine.stop()
        # same instance re-initialized by a fresh engine
        engine2, acq2, _ = make_acquire_engine(
            tmp_path, start=False
        )
        engine2.start()
        assert acq2.health().status is HealthStatus.OK
        assert acq2.instruments.resolve("AAPL").instrument_id
        engine2.stop()

    def test_shutdown_cancels_engine(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        inst = equity()
        acq.instruments.register(inst)
        acq.shutdown("bye")
        job = acq.engine.run(
            [quote_request(inst, force=True)],
        )
        # shutdown sets the cancel flag: work no longer executes
        assert all(
            o.status.value == "CANCELLED" for o in job.outcomes
        )
        engine.stop()


class TestStatusReportAndMetrics:
    def test_status_report_shape(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path, providers={})
        try:
            rep = acq.status_report()
            assert "providers" in rep
            assert len(rep["providers"]) >= 6
            # keyless frankfurter is configured-but-not-live:
            # never reported OPERATIONAL without observed success
            row = next(
                x for x in rep["providers"]
                if x["provider_id"] == "frankfurter"
            )
            assert row["status"] != "OPERATIONAL"
            assert row["health"]["status"] != "OPERATIONAL"
            assert row["verification"]["live_verified"] is False
        finally:
            engine.stop()

    def test_metrics_snapshot(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            m = acq.metrics()
            for key in ("counters", "providers", "cache",
                        "quality", "jobs"):
                assert key in m
        finally:
            engine.stop()
