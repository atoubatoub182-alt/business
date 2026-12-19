"""Groups 17+18: Data versioning, lineage & provenance/audit."""

from __future__ import annotations

import pytest

from data_utils import make_engine, memory_engine
from omar_data import (
    DataNotFoundError,
    DataValidationError,
    NamespaceError,
    ProvenanceStore,
    SchemaError,
    content_hash,
)


@pytest.fixture()
def prov(tmp_path):
    eng = make_engine(tmp_path)
    p = ProvenanceStore(eng)
    yield p
    eng.close()


class TestVersioning:
    def test_first_record_is_version_1(self, prov):
        r = prov.record(
            "instrument", "AAPL", {"px": "100.0"},
            namespace="finance", source="vendor-a",
        )
        assert r.version == 1
        assert r.parent_hash is None
        assert r.source == "vendor-a"
        assert r.payload == {"px": "100.0"}

    def test_subsequent_versions_increment(self, prov):
        prov.record("instrument", "AAPL", {"px": "100.0"},
                    namespace="finance", source="vendor-a")
        r2 = prov.record("instrument", "AAPL", {"px": "101.5"},
                         namespace="finance", source="vendor-b")
        assert r2.version == 2
        assert r2.parent_hash is not None

    def test_unchanged_content_does_not_create_phantom_version(
        self, prov
    ):
        r1 = prov.record("instrument", "AAPL", {"px": "100.0"},
                         namespace="finance", source="a")
        r2 = prov.record("instrument", "AAPL", {"px": "100.0"},
                         namespace="finance", source="b")
        assert r2.version == r1.version == 1
        assert len(prov.history("instrument", "AAPL",
                                namespace="finance")) == 1

    def test_history_newest_first(self, prov):
        for i in range(5):
            prov.record("instrument", "AAPL", {"px": str(i)},
                        namespace="finance", source="s")
        hist = prov.history("instrument", "AAPL", namespace="finance")
        assert [h.version for h in hist] == [5, 4, 3, 2, 1]

    def test_get_specific_version(self, prov):
        prov.record("instrument", "AAPL", {"px": "1"},
                    namespace="finance", source="s")
        prov.record("instrument", "AAPL", {"px": "2"},
                    namespace="finance", source="s")
        v1 = prov.get_version("instrument", "AAPL", 1,
                              namespace="finance")
        assert v1.payload == {"px": "1"}
        with pytest.raises(DataNotFoundError):
            prov.get_version("instrument", "AAPL", 99,
                             namespace="finance")

    def test_missing_entity_latest_is_none(self, prov):
        assert prov.latest("instrument", "MSFT",
                           namespace="finance") is None

    def test_changed_between(self, prov):
        prov.record("instrument", "AAPL", {"px": "1"},
                    namespace="finance", source="s")
        prov.record("instrument", "AAPL", {"px": "2"},
                    namespace="finance", source="s")
        assert prov.changed_between(
            "instrument", "AAPL", 1, 2, namespace="finance"
        ) is True
        assert prov.changed_between(
            "instrument", "AAPL", 1, 1, namespace="finance"
        ) is False

    def test_entities_list(self, prov):
        for eid in ("MSFT", "AAPL", "TSLA"):
            prov.record("instrument", eid, {"px": "1"},
                        namespace="finance", source="s")
        prov.record("instrument", "OTHER", {"px": "1"},
                    namespace="ops", source="s")
        assert prov.entities("instrument",
                             namespace="finance") == [
            "AAPL", "MSFT", "TSLA"
        ]

    def test_namespace_isolation(self, prov):
        prov.record("instrument", "AAPL", {"px": "100"},
                    namespace="finance", source="s")
        prov.record("instrument", "AAPL", {"px": "999"},
                    namespace="ops", source="s")
        fin = prov.latest("instrument", "AAPL", namespace="finance")
        ops = prov.latest("instrument", "AAPL", namespace="ops")
        assert fin.payload == {"px": "100"}
        assert ops.payload == {"px": "999"}
        # each namespace has its own version-1
        assert fin.version == 1 and ops.version == 1

    def test_invalid_namespace_rejected(self, prov):
        with pytest.raises(NamespaceError):
            prov.record("t", "id", {}, namespace="BAD")

    def test_missing_entity_identity_rejected(self, prov):
        with pytest.raises(DataValidationError):
            prov.record("", "id", {}, namespace="finance")
        with pytest.raises(DataValidationError):
            prov.record("t", "", {}, namespace="finance")

    def test_content_hash_is_canonical(self):
        h1 = content_hash({"a": 1, "b": 2})
        h2 = content_hash({"b": 2, "a": 1})
        assert h1 == h2
        assert h1 != content_hash({"a": 1, "b": 3})

    def test_record_emits_event(self, tmp_path):
        events: list[tuple[str, dict]] = []
        eng = make_engine(tmp_path)
        p = ProvenanceStore(
            eng, emit=lambda t, pl: events.append((t, dict(pl)))
        )
        p.record("t", "id", {"x": 1}, namespace="finance", source="s")
        assert any(t == "data.version.recorded" for t, _ in events)
        eng.close()


class TestLineage:
    def test_lineage_chain_links(self, prov):
        for px in ("1", "2", "3"):
            prov.record("instrument", "AAPL", {"px": px},
                        namespace="finance", source="s")
        chain = prov.lineage("instrument", "AAPL",
                             namespace="finance")
        assert [c.version for c in chain] == [1, 2, 3]
        # each parent hash matches the previous payload hash
        for prev, curr in zip(chain, chain[1:]):
            assert curr.parent_hash == prev.payload_hash

    def test_lineage_broken_link_detected(self, prov):
        prov.record("t", "id", {"v": 1}, namespace="finance", source="s")
        prov.record("t", "id", {"v": 2}, namespace="finance", source="s")
        # tamper with history directly to break the chain
        prov._engine.execute(
            "UPDATE _data_version_history SET parent_hash = 'tampered' "
            "WHERE version = 2"
        )
        with pytest.raises(SchemaError) as exc:
            prov.lineage("t", "id", namespace="finance")
        assert exc.value.code == "LINEAGE_BROKEN"

    def test_single_version_lineage(self, prov):
        prov.record("t", "id", {"v": 1}, namespace="finance", source="s")
        chain = prov.lineage("t", "id", namespace="finance")
        assert len(chain) == 1
        assert chain[0].parent_hash is None


class TestEventVsIngestionTime:
    def test_occurred_at_must_be_timezone_aware(self, prov):
        with pytest.raises(DataValidationError):
            prov.record(
                "trade", "t1", {"px": "1"},
                namespace="finance", source="s",
                occurred_at="2026-12-18T10:00:00",  # naive
            )

    def test_occurred_at_accepts_aware_datetime(self, prov):
        r = prov.record(
            "trade", "t1", {"px": "1"},
            namespace="finance", source="s",
            occurred_at="2026-12-18T10:00:00+00:00",
        )
        assert r.occurred_at == "2026-12-18T10:00:00+00:00"
        assert r.recorded_at != r.occurred_at  # ingestion is "now"

    def test_occurred_at_must_be_iso(self, prov):
        with pytest.raises(DataValidationError):
            prov.record(
                "trade", "t1", {}, namespace="finance", source="s",
                occurred_at="yesterday",
            )

    def test_event_time_stored_distinct_from_record_time(self, prov):
        r = prov.record(
            "trade", "t1", {"px": "1"},
            namespace="finance", source="s",
            occurred_at="2020-01-01T00:00:00+00:00",
        )
        # event happened in 2020; it was ingested now (2026)
        assert r.occurred_at.startswith("2020")
        assert r.recorded_at >= "2026"


class TestSnapshot:
    def test_snapshot_reproducible(self, prov):
        prov.record("t", "a", {"v": 1}, namespace="finance", source="s")
        prov.record("t", "b", {"v": 2}, namespace="finance", source="s")
        s1 = prov.snapshot(namespace="finance")
        s2 = prov.snapshot(namespace="finance")
        assert s1["count"] == 2
        assert s1["snapshot_sha256"] == s2["snapshot_sha256"]

    def test_snapshot_detects_changes(self, prov):
        prov.record("t", "a", {"v": 1}, namespace="finance", source="s")
        s1 = prov.snapshot(namespace="finance")
        prov.record("t", "a", {"v": 2}, namespace="finance", source="s")
        s2 = prov.snapshot(namespace="finance")
        assert s1["snapshot_sha256"] != s2["snapshot_sha256"]
        assert s2["records"][0]["payload"] == {"v": 2}

    def test_snapshot_scoped_by_type_and_namespace(self, prov):
        prov.record("t", "a", {"v": 1}, namespace="finance", source="s")
        prov.record("u", "b", {"v": 2}, namespace="finance", source="s")
        prov.record("t", "c", {"v": 3}, namespace="ops", source="s")
        s = prov.snapshot(namespace="finance", entity_type="t")
        assert s["count"] == 1
        assert s["records"][0]["entity_id"] == "a"


class TestAuditLog:
    def test_audit_records_and_reads(self, prov):
        ev = prov.audit(
            "record.updated", namespace="finance",
            entity_type="instrument", entity_id="AAPL",
            actor="analyst-1", details={"field": "px"},
            correlation_id="corr-1",
        )
        assert ev.seq >= 1
        assert ev.action == "record.updated"
        events = prov.audit_events(namespace="finance")
        assert events[0].entity_id == "AAPL"
        assert events[0].details["field"] == "px"
        assert events[0].correlation_id == "corr-1"

    def test_audit_filters(self, prov):
        prov.audit("a1", namespace="finance")
        prov.audit("a2", namespace="finance")
        prov.audit("a1", namespace="ops")
        assert len(prov.audit_events(action="a1")) == 2
        assert len(prov.audit_events(namespace="ops")) == 1

    def test_audit_requires_action(self, prov):
        with pytest.raises(DataValidationError):
            prov.audit("", namespace="finance")

    def test_audit_log_is_immutable_update(self, prov):
        prov.audit("something", namespace="finance")
        with pytest.raises(Exception) as exc:
            prov._engine.execute(
                "UPDATE _data_audit_log SET action = 'tampered'"
            )
        # SQLite trigger aborts — append-only is enforced, not a policy
        assert "append-only" in str(exc.value)

    def test_audit_log_is_immutable_delete(self, prov):
        prov.audit("something", namespace="finance")
        with pytest.raises(Exception) as exc:
            prov._engine.execute("DELETE FROM _data_audit_log")
        assert "append-only" in str(exc.value)

    def test_audit_emits_redacted_event(self, tmp_path):
        events: list[tuple[str, dict]] = []
        eng = make_engine(tmp_path)
        p = ProvenanceStore(
            eng, emit=lambda t, pl: events.append((t, dict(pl)))
        )
        p.audit("x", namespace="finance", details={"k": "v"})
        assert any(t == "data.audit.recorded" for t, _ in events)
        eng.close()

    def test_audit_namespace_isolation(self, prov):
        prov.audit("act", namespace="finance")
        prov.audit("act", namespace="ops")
        assert len(prov.audit_events(namespace="finance")) == 1
        assert len(prov.audit_events(namespace="ops")) == 1
