"""Relationships: temporal, evidence-backed, endpoint validation."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import (
    KnowledgeStatus,
    RelationshipNotFoundError,
    RelationshipValidationError,
)


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestRecord:
    def test_record_significant_requires_evidence(self, env):
        _, mod, ids = env
        with pytest.raises(RelationshipValidationError,
                           match="requires"):
            mod.record_relationship(ids["apple"], ids["nasdaq"],
                                    "LISTED_ON")

    def test_record_with_evidence(self, env):
        _, mod, ids = env
        rel, created = mod.record_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            evidence_refs=[{"evidence_id": "ev-1"}])
        assert created is True
        assert rel.rel_type == "LISTED_ON"
        assert len(rel.evidence_refs) == 1

    def test_record_with_source_ok(self, env):
        _, mod, ids = env
        rel, _ = mod.record_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            source_refs=["sec_edgar"])
        assert rel.source_refs[0].source_id == "sec_edgar"

    def test_weak_type_needs_no_evidence(self, env):
        _, mod, ids = env
        rel, created = mod.record_relationship(
            ids["apple"], ids["wire"], "RELATED_TO")
        assert created is True

    def test_idempotent_insert(self, env):
        _, mod, ids = env
        a, c1 = mod.record_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            evidence_refs=["ev-1"])
        b, c2 = mod.record_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            evidence_refs=["ev-1"])
        assert c1 is True and c2 is False
        assert a.rel_id == b.rel_id

    def test_unknown_endpoint_rejected(self, env):
        _, mod, ids = env
        with pytest.raises(RelationshipValidationError,
                           match="unknown relationship endpoint"):
            mod.record_relationship(ids["apple"], "ent-" + "0" * 32,
                                    "OWNS", evidence_refs=["ev-1"])

    def test_self_relationship_rejected(self, env):
        _, mod, ids = env
        with pytest.raises(Exception, match="self"):
            mod.record_relationship(ids["apple"], ids["apple"],
                                    "OWNS", evidence_refs=["ev-1"])

    def test_get_missing_raises(self, env):
        _, mod, ids = env
        with pytest.raises(RelationshipNotFoundError):
            mod.relationships.get("rel-" + "0" * 32)


class TestTemporal:
    def test_active_at_filter(self, env):
        _, mod, ids = env
        rel, _ = mod.record_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            valid_from=ts(-1000), valid_to=ts(-500),
            evidence_refs=["ev-1"])
        # inside the valid window → returned
        inside = mod.relationships.query(active_at=ts(-750))
        assert any(r.rel_id == rel.rel_id for r in inside)
        # after valid_to → excluded
        after = mod.relationships.query(active_at=ts(-100))
        assert all(r.rel_id != rel.rel_id for r in after)
        # before valid_from → excluded
        before = mod.relationships.query(active_at=ts(-2000))
        assert all(r.rel_id != rel.rel_id for r in before)

    def test_no_valid_from_means_always_valid(self, env):
        _, mod, ids = env
        rel, _ = mod.record_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            evidence_refs=["ev-1"])
        assert rel.is_valid_at(ts(-100000)) is True
        assert rel.is_valid_at(ts(100000)) is True

    def test_all_of_returns_both_directions(self, env):
        _, mod, ids = env
        mod.record_relationship(ids["apple"], ids["nasdaq"],
                                "LISTED_ON", evidence_refs=["ev-1"])
        mod.record_relationship(ids["wire"], ids["apple"],
                                "SUPPLIES", evidence_refs=["ev-2"])
        rows = mod.relationships.all_of(ids["apple"])
        assert len(rows) == 2


class TestInvalidateAndRevise:
    def test_invalidate_keeps_row(self, env):
        _, mod, ids = env
        rel, _ = mod.record_relationship(
            ids["apple"], ids["wire"], "SUPPLIES",
            evidence_refs=["ev-1"])
        inv = mod.relationships.invalidate(rel.rel_id,
                                          reason="contract ended")
        assert inv.status is KnowledgeStatus.INVALIDATED
        assert inv.valid_to is not None
        stored = mod.relationships.get(rel.rel_id)
        assert stored.status is KnowledgeStatus.INVALIDATED

    def test_invalidate_requires_reason(self, env):
        _, mod, ids = env
        rel, _ = mod.record_relationship(
            ids["apple"], ids["wire"], "SUPPLIES",
            evidence_refs=["ev-1"])
        with pytest.raises(RelationshipValidationError,
                           match="reason"):
            mod.relationships.invalidate(rel.rel_id, reason="  ")

    def test_invalidate_twice_blocked(self, env):
        _, mod, ids = env
        rel, _ = mod.record_relationship(
            ids["apple"], ids["wire"], "SUPPLIES",
            evidence_refs=["ev-1"])
        mod.relationships.invalidate(rel.rel_id, reason="x")
        with pytest.raises(RelationshipValidationError,
                           match="not active"):
            mod.relationships.invalidate(rel.rel_id, reason="y")

    def test_revise_properties_appends_revision(self, env):
        _, mod, ids = env
        rel, _ = mod.record_relationship(
            ids["apple"], ids["wire"], "SUPPLIES",
            evidence_refs=["ev-1"], properties={"share": 0.2})
        rel2 = mod.relationships.revise_properties(
            rel.rel_id, {"share": 0.3})
        assert rel2.properties["share"] == 0.3
        assert rel2.version == rel.version + 1
        revs = mod.temporal.revisions_of("relationship", rel.rel_id)
        assert len(revs) >= 1


class TestQueries:
    def test_query_by_type(self, env):
        _, mod, ids = env
        mod.record_relationship(ids["apple"], ids["nasdaq"],
                                "LISTED_ON", evidence_refs=["ev-1"])
        mod.record_relationship(ids["apple"], ids["wire"],
                                "SUPPLIES", evidence_refs=["ev-2"])
        rows = mod.relationships.query(from_id=ids["apple"],
                                       rel_type="LISTED_ON")
        assert len(rows) == 1

    def test_query_status_filter(self, env):
        _, mod, ids = env
        rel, _ = mod.record_relationship(
            ids["apple"], ids["wire"], "SUPPLIES",
            evidence_refs=["ev-1"])
        mod.relationships.invalidate(rel.rel_id, reason="ended")
        active = mod.relationships.query(from_id=ids["apple"])
        assert active == []
        all_rows = mod.relationships.query(from_id=ids["apple"],
                                           status=None)
        assert len(all_rows) == 1
