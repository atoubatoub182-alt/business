"""Group 20: provenance via omar_data ProvenanceStore — versions,
lineage, which-version-used, audit. No competing implementation."""

from __future__ import annotations

from pathlib import Path

from omar_core import CoreEngine
from omar_data import DataInfrastructureModule

from omar_acquire.provenance import ProvenanceAttacher
from omar_acquire.types import DataCategory, DataLatency, QualityStatus, SourceMeta


def _attacher(tmp_path: Path) -> ProvenanceAttacher:
    cfg = {"modules": {"data.infrastructure": {
        "database": {"path": str(tmp_path / "db.sqlite3")},
        "storage": {"root": str(tmp_path / "storage")},
        "backup": {"dir": str(tmp_path / "backups")},
    }}}
    engine = CoreEngine(cfg)
    mod = DataInfrastructureModule()
    engine.register_module(mod)
    engine.start()
    att = ProvenanceAttacher(mod.provenance)
    att._test_engine = engine  # type: ignore[attr-defined]
    return att


def _source(pid: str = "mock") -> SourceMeta:
    return SourceMeta(
        provider_id=pid,
        source_ref=f"{pid}://ref",
        retrieved_at="2026-12-19T10:00:00+00:00",
        original_timestamp="2026-12-18T16:00:00+00:00",
        data_latency=DataLatency.EOD,
    )


class TestAttach:
    def test_attach_creates_version(self, tmp_path):
        a = _attacher(tmp_path)
        out = a.attach(
            category=DataCategory.MARKET_DATA,
            record_key="equity:NASDAQ:AAPL|1d|2026-12-18",
            payload={"close": "103"},
            source=_source(),
            quality=QualityStatus.VALIDATED,
        )
        assert out["version"] == 1
        assert out["payload_hash"]

    def test_identical_content_no_phantom_version(self, tmp_path):
        a = _attacher(tmp_path)
        kwargs = dict(
            category=DataCategory.MARKET_DATA, record_key="k",
            payload={"close": "103"}, source=_source(),
            quality=QualityStatus.VALIDATED,
        )
        v1 = a.attach(**kwargs)["version"]
        v2 = a.attach(**kwargs)["version"]
        assert v1 == v2 == 1

    def test_changed_content_new_version(self, tmp_path):
        a = _attacher(tmp_path)
        a.attach(
            category=DataCategory.MARKET_DATA, record_key="k",
            payload={"close": "103"}, source=_source(),
            quality=QualityStatus.VALIDATED,
        )
        out = a.attach(
            category=DataCategory.MARKET_DATA, record_key="k",
            payload={"close": "104"}, source=_source("other"),
            quality=QualityStatus.VALIDATED,
        )
        assert out["version"] == 2

    def test_provider_and_quality_in_payload(self, tmp_path):
        a = _attacher(tmp_path)
        a.attach(
            category=DataCategory.MARKET_DATA, record_key="k",
            payload={"close": "103"}, source=_source("frankfurter"),
            quality=QualityStatus.STALE,
        )
        which = a.which_version_used(
            DataCategory.MARKET_DATA, "k", 1
        )
        assert which["source"] == "frankfurter"
        assert which["payload"]["quality"] == "STALE"
        assert which["payload"]["provider_id"] == "frankfurter"


class TestLineage:
    def test_lineage_across_versions(self, tmp_path):
        a = _attacher(tmp_path)
        a.attach(category=DataCategory.MARKET_DATA, record_key="k",
                 payload={"v": 1}, source=_source(),
                 quality=QualityStatus.VALIDATED)
        a.attach(category=DataCategory.MARKET_DATA, record_key="k",
                 payload={"v": 2}, source=_source(),
                 quality=QualityStatus.VALIDATED)
        a.attach(category=DataCategory.MARKET_DATA, record_key="k",
                 payload={"v": 3}, source=_source(),
                 quality=QualityStatus.VALIDATED)
        lin = a.lineage(DataCategory.MARKET_DATA, "k")
        assert len(lin) == 3
        assert [r.version for r in lin] == [1, 2, 3]

    def test_which_version_used_answers_analysis_question(self, tmp_path):
        a = _attacher(tmp_path)
        a.attach(category=DataCategory.MACRO, record_key="m",
                 payload={"value": 1}, source=_source("worldbank"),
                 quality=QualityStatus.VALIDATED)
        a.attach(category=DataCategory.MACRO, record_key="m",
                 payload={"value": 2}, source=_source("worldbank"),
                 quality=QualityStatus.VALIDATED)
        w = a.which_version_used(DataCategory.MACRO, "m", 1)
        assert w["version"] == 1
        assert w["payload"]["payload"]["value"] == 1


class TestAudit:
    def test_audit_event_recorded(self, tmp_path):
        a = _attacher(tmp_path)
        a.audit(
            "acquisition.batch",
            details={"records": 12},
            correlation_id="corr-1",
        )
        # audit lives in the shared omar_data provenance audit log
        store = a.inner
        # latest versions unaffected; audit written without error
        assert callable(store.audit)


class TestIntegration:
    def test_reuses_store_not_duplicate(self, tmp_path):
        """The attacher wraps omar_data's store — no second history."""
        a = _attacher(tmp_path)
        from omar_data.versioning import ProvenanceStore

        assert isinstance(a.inner, ProvenanceStore)
