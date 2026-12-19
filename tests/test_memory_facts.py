"""Fact memory: typed values, revisions, supersession, verification
boundaries, evidence retention."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import (
    ChangeKind,
    FactNotFoundError,
    FactStateError,
    FactValidationError,
    FactDataType,
    KnowledgeStatus,
    ReviewState,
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
    def test_record_fact(self, env):
        _, mod, ids = env
        f, created = mod.record_fact(
            ids["apple"], "financial.revenue", "400000000000",
            data_type=FactDataType.DECIMAL, currency="USD",
            valid_from=ts(-10080), valid_to=ts(0))
        assert created is True
        assert f.value_decimal == 400000000000
        assert mod.facts.get(f.fact_id) == f

    def test_record_idempotent(self, env):
        _, mod, ids = env
        a, c1 = mod.record_fact(ids["apple"], "p", "1")
        b, c2 = mod.record_fact(ids["apple"], "p", "1")
        assert c1 is True and c2 is False
        assert a.fact_id == b.fact_id

    def test_different_values_different_facts(self, env):
        _, mod, ids = env
        a, _ = mod.record_fact(ids["apple"], "p", "1")
        b, _ = mod.record_fact(ids["apple"], "p", "2")
        assert a.fact_id != b.fact_id

    def test_missing_value_stays_none(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "financial.eps", None,
                               data_type=FactDataType.DECIMAL)
        assert f.object_value is None

    def test_evidence_refs_preserved(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(
            ids["apple"], "p", "1",
            evidence_refs=[{"evidence_id": "ev-1"},
                           {"evidence_id": "ev-2"}])
        assert {e.evidence_id for e in f.evidence_refs} == \
            {"ev-1", "ev-2"}

    def test_get_missing_raises(self, env):
        _, mod, ids = env
        with pytest.raises(FactNotFoundError):
            mod.facts.get("fact-" + "0" * 32)


class TestRevise:
    def test_revise_preserves_history(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "p", "100",
                               data_type=FactDataType.DECIMAL)
        f2 = mod.facts.revise(f.fact_id, value="105",
                              change_kind=ChangeKind.SOURCE_CORRECTION,
                              note="tick correction")
        assert f2.version == 2
        assert f2.object_value == "105"
        revs = mod.facts.revisions(f.fact_id)
        assert len(revs) == 1
        assert revs[0].snapshot["object_value"] == "100"

    def test_revise_never_drops_evidence(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(
            ids["apple"], "p", "1",
            evidence_refs=[{"evidence_id": "ev-1"}])
        f2 = mod.facts.revise(f.fact_id, value="2",
                              evidence_refs=[{"evidence_id": "ev-2"}])
        assert {e.evidence_id for e in f2.evidence_refs} == \
            {"ev-1", "ev-2"}

    def test_revise_noop_returns_same(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "p", "1")
        f2 = mod.facts.revise(f.fact_id)
        assert f2 == f

    def test_revise_superseded_blocked(self, env):
        _, mod, ids = env
        old, _ = mod.record_fact(ids["apple"], "p", "1")
        new, _ = mod.record_fact(ids["apple"], "p", "2")
        mod.facts.supersede(old.fact_id, new, reason="updated")
        with pytest.raises(FactStateError, match="superseded"):
            mod.facts.revise(old.fact_id, value="3")


class TestSupersession:
    def test_supersede_links_both_ways(self, env):
        _, mod, ids = env
        old, _ = mod.record_fact(ids["apple"], "p", "1")
        new, _ = mod.record_fact(ids["apple"], "p", "2")
        stored_old, _ = mod.facts.supersede(
            old.fact_id, new, reason="revised figure")
        assert stored_old.status is KnowledgeStatus.SUPERSEDED
        assert stored_old.superseded_by == new.fact_id
        assert stored_old.supersession_reason == "revised figure"
        # old still queryable
        rows = mod.facts.search(status="superseded")
        assert any(r.fact_id == old.fact_id for r in rows)

    def test_supersede_requires_reason(self, env):
        _, mod, ids = env
        old, _ = mod.record_fact(ids["apple"], "p", "1")
        new, _ = mod.record_fact(ids["apple"], "p", "2")
        with pytest.raises(FactValidationError, match="reason"):
            mod.facts.supersede(old.fact_id, new, reason="")

    def test_supersede_self_blocked(self, env):
        _, mod, ids = env
        old, _ = mod.record_fact(ids["apple"], "p", "1")
        with pytest.raises(FactValidationError, match="itself"):
            mod.facts.supersede(old.fact_id, old, reason="x")

    def test_double_supersede_blocked(self, env):
        _, mod, ids = env
        a, _ = mod.record_fact(ids["apple"], "p", "1")
        b, _ = mod.record_fact(ids["apple"], "p", "2")
        c, _ = mod.record_fact(ids["apple"], "p", "3")
        mod.facts.supersede(a.fact_id, b, reason="r1")
        with pytest.raises(FactStateError, match="already superseded"):
            mod.facts.supersede(a.fact_id, c, reason="r2")


class TestVerificationBoundaries:
    def test_default_unverified(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "p", "1")
        assert f.verification_state == "unverified"

    def test_set_verification_valid_state(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "p", "1")
        f2 = mod.facts.set_verification(f.fact_id, "supported")
        assert f2.verification_state == "supported"

    def test_set_verification_invalid_state_rejected(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "p", "1")
        with pytest.raises(ValueError, match="unknown verification"):
            mod.facts.set_verification(f.fact_id, "definitely_true")

    def test_verification_change_recorded_in_history(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "p", "1")
        mod.facts.set_verification(f.fact_id, "disputed")
        revs = mod.facts.revisions(f.fact_id)
        assert any("verification_state" in r.changed_fields
                   for r in revs)

    def test_review_state_flow(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "p", "1")
        f2 = mod.facts.set_review(f.fact_id, ReviewState.PENDING)
        assert f2.review_state is ReviewState.PENDING


class TestSearch:
    def test_search_by_subject_and_predicate(self, env):
        _, mod, ids = env
        mod.record_fact(ids["apple"], "financial.revenue", "1")
        mod.record_fact(ids["apple"], "financial.debt", "2")
        mod.record_fact(ids["nasdaq"], "financial.revenue", "3")
        rows = mod.facts.search(subject_id=ids["apple"],
                                predicate="financial.revenue")
        assert len(rows) == 1

    def test_search_by_verification_state(self, env):
        _, mod, ids = env
        a, _ = mod.record_fact(ids["apple"], "p1", "1")
        b, _ = mod.record_fact(ids["apple"], "p2", "2")
        mod.facts.set_verification(a.fact_id, "verified")
        rows = mod.facts.search(verification_state="verified")
        assert [r.fact_id for r in rows] == [a.fact_id]

    def test_by_state_counts(self, env):
        _, mod, ids = env
        a, _ = mod.record_fact(ids["apple"], "p1", "1")
        b, _ = mod.record_fact(ids["apple"], "p2", "2")
        mod.facts.set_verification(a.fact_id, "verified")
        counts = mod.facts.by_state()
        assert counts.get("verified") == 1
        assert counts.get("unverified", 0) >= 1

    def test_search_limit(self, env):
        _, mod, ids = env
        for i in range(10):
            mod.record_fact(ids["apple"], f"p{i}", str(i))
        assert len(mod.facts.search(limit=4)) == 4


class TestRevisionKinds:
    def test_historical_revision_snapshot_retains_all_fields(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(
            ids["apple"], "gdp", "2.1", units="percent",
            currency=None, valid_from=ts(-500),
            evidence_refs=[{"evidence_id": "ev-9"}])
        mod.facts.revise(f.fact_id, value="2.4",
                         change_kind=ChangeKind.HISTORICAL_REVISION,
                         note="second estimate")
        revs = mod.facts.revisions(f.fact_id)
        snap = revs[0].snapshot
        assert snap["object_value"] == "2.1"
        assert snap["units"] == "percent"
        assert snap["evidence_refs"][0]["evidence_id"] == "ev-9"
