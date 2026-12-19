"""Learning loop: admission policies, gate, gaps, patterns, review."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import AdmissionPolicy, ReviewState


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    ev = engine.get_service("evidence.registry")
    rec, _ = ev.record(
        evidence_type="regulatory_filing", source_id="sec_edgar",
        payload={"filing_id": "f-l1", "issuer": ids["apple"],
                 "period": "FY2025", "metric": "revenue",
                 "value": "400000000000"},
        acquired_at=ts(-30), subject=ids["apple"],
        metric="revenue", value="400000000000", period="FY2025")
    try:
        yield engine, mod, ids, rec.evidence_id
    finally:
        engine.stop()


class TestAdmissionPolicies:
    def test_default_policy_requires_evidence(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_fact(
            ids["apple"], "policy.no_evidence", "1")
        assert out.accepted is False
        assert "evidence" in out.reason.lower()
        assert out.stored_id is None

    def test_evidence_accepts(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_fact(
            ids["apple"], "policy.with_evidence", "2",
            evidence_refs=[{"evidence_id": ev_id}])
        assert out.accepted is True
        assert out.stored_id
        stored = mod.facts.get(out.stored_id)
        assert stored is not None

    def test_store_immediately_policy(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_fact(
            ids["apple"], "policy.immediate", "3",
            policy=AdmissionPolicy.STORE_IMMEDIATELY)
        assert out.accepted is True
        stored = mod.facts.get(out.stored_id)
        assert stored.verification_state == "unverified"

    def test_store_unverified_keeps_state(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_fact(
            ids["apple"], "policy.unverified", "4",
            policy=AdmissionPolicy.STORE_UNVERIFIED)
        assert out.accepted is True
        stored = mod.facts.get(out.stored_id)
        assert stored.verification_state == "unverified"

    def test_reject_policy(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_fact(
            ids["apple"], "policy.rejected", "5",
            policy=AdmissionPolicy.REJECT)
        assert out.accepted is False
        assert out.stored_id is None

    def test_task_context_only_never_durable(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_fact(
            ids["apple"], "policy.task", "6",
            policy=AdmissionPolicy.TASK_CONTEXT_ONLY)
        assert out.accepted is False
        assert out.stored_id is None

    def test_human_review_flow(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_fact(
            ids["apple"], "policy.review", "7",
            policy=AdmissionPolicy.REQUIRE_REVIEW)
        assert out.review_state == ReviewState.PENDING.value
        queue = mod.learning.review_queue()
        assert any(f.fact_id == out.stored_id for f in queue)
        # review queue never auto-promotes
        stored = mod.facts.get(out.stored_id)
        assert stored.verification_state == "unverified"

    def test_policy_configuration(self, env):
        engine, mod, ids, ev_id = env
        mod.learning.set_admission_policy(
            "news", AdmissionPolicy.STORE_IMMEDIATELY)
        assert mod.learning.admission_policy("news") is \
            AdmissionPolicy.STORE_IMMEDIATELY
        # default remains evidence-first for facts
        assert mod.learning.admission_policy("fact") is \
            AdmissionPolicy.REQUIRE_EVIDENCE

    def test_per_kind_policies_independent(self, env):
        engine, mod, ids, ev_id = env
        mod.learning.set_admission_policy(
            "event", AdmissionPolicy.STORE_UNVERIFIED)
        assert mod.learning.admission_policy("event") is \
            AdmissionPolicy.STORE_UNVERIFIED
        assert mod.learning.admission_policy("fact") is \
            AdmissionPolicy.REQUIRE_EVIDENCE


class TestGate:
    def test_repeated_claims_not_promoted(self, env):
        engine, mod, ids, ev_id = env
        for _ in range(3):
            out = mod.learning.learn_fact(
                ids["apple"], "gate.repeat", "9")
            assert out.accepted is False
        # nothing stored
        rows = [f for f in mod.facts.search(subject_id=ids["apple"])
                if f.predicate == "gate.repeat"]
        assert rows == []

    def test_unverified_stays_unverified(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_fact(
            ids["apple"], "gate.unverified", "10",
            policy=AdmissionPolicy.STORE_UNVERIFIED)
        stored = mod.facts.get(out.stored_id)
        assert stored.verification_state == "unverified"
        # learning never self-verifies
        promoted = mod.learning._verify_via_evidence(stored)
        assert promoted.verification_state == "unverified"

    def test_assertion_count_is_metadata_only(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_fact(
            ids["apple"], "gate.counted", "11",
            evidence_refs=[{"evidence_id": ev_id}])
        n1 = mod.learning.assertion_count(out.stored_id)
        mod.learning._count_assertion(out.stored_id)
        n2 = mod.learning.assertion_count(out.stored_id)
        assert n2 > n1
        stored = mod.facts.get(out.stored_id)
        # repetition never changes verification
        assert stored.verification_state == "unverified"

    def test_verify_via_evidence_requires_verified_claim(self, env):
        engine, mod, ids, ev_id = env
        claims = engine.get_service("claims.registry")
        from omar_memory import KnowledgeFact
        f = KnowledgeFact.create(ids["apple"], "gate.r", "11")
        # evidence alone does not verify
        plain = mod.learning._verify_via_evidence(f)
        assert plain.verification_state == "unverified"
        # a verified claim linked to the fact does
        claim, _ = claims.create(
            text="r", category="fundamental",
            subject=ids["apple"], predicate="gate.r")
        claims.apply_assessment(
            claim.claim_id, status="verified",
            supporting_ids=[ev_id], contradicting_ids=(),
            confidence={"overall": 0.9})
        f2 = KnowledgeFact.create(ids["apple"], "gate.r2", "12",
                                  evidence_refs=[
                                      {"evidence_id": ev_id}],
                                  claim_refs=[claim.claim_id])
        mod.facts._store.put_fact(f2)     # persisted before verify
        promoted = mod.learning._verify_via_evidence(f2)
        assert promoted.verification_state == "verified"


class TestRelationships:
    def test_relationship_requires_evidence(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON")
        assert out.accepted is False

    def test_relationship_with_evidence(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            evidence_refs=[{"evidence_id": ev_id}])
        assert out.accepted is True
        rows = mod.relationships.query(
            from_id=ids["apple"], to_id=ids["nasdaq"])
        assert len(rows) == 1


class TestEntityCandidates:
    def test_candidate_never_auto_merges(self, env):
        engine, mod, ids, ev_id = env
        out = mod.learning.learn_entity_candidate(
            "Apple Inc", "company")
        # existing apple found by exact name → resolve, no new entity
        assert out["state"] in ("resolved", "ambiguous",
                                "unresolved")
        rows = mod.entities.search(query="Apple")
        assert len(rows) == 1

    def test_unknown_candidate_not_created(self, env):
        engine, mod, ids, ev_id = env
        mod.learning.learn_entity_candidate(
            "Nonexistent Zebra Corp", "company")
        rows = mod.entities.search(query="Nonexistent Zebra")
        assert rows == []


class TestGaps:
    def test_gap_detection(self, env):
        engine, mod, ids, ev_id = env
        gaps = mod.learning.detect_gaps(ids["nasdaq"])
        assert gaps
        assert all(g["subject_id"] == ids["nasdaq"]
                   for g in gaps)
        assert all("missing_predicate" in g for g in gaps)

    def test_gap_event_emitted(self, env):
        from memory_utils import subscribe
        engine, mod, ids, ev_id = env
        seen = subscribe(engine, ["memory.knowledge_gap_detected"])
        mod.learning.detect_gaps(ids["nasdaq"])
        assert len(seen) >= 1
        assert seen[0]["schema"] == "memory.v1"

    def test_no_gap_for_populated_entity(self, env):
        engine, mod, ids, ev_id = env
        mod.record_fact(ids["apple"], "financial.revenue", "1")
        gaps = mod.learning.detect_gaps(ids["apple"])
        assert not any(g["missing_predicate"] == "financial.revenue"
                       for g in gaps)


class TestPatterns:
    def test_pattern_recorded(self, env):
        engine, mod, ids, ev_id = env
        pat = mod.learning.record_pattern(
            "recurring:earnings_drift", frequency=4,
            entity_type="company", related_ids=[ids["apple"]],
            confidence=0.6)
        assert pat.confidence == 0.6
        assert pat.pattern_id.startswith("lp-")

    def test_pattern_repeat_increments(self, env):
        engine, mod, ids, ev_id = env
        p1 = mod.learning.record_pattern("recurring:a", frequency=1)
        p2 = mod.learning.record_pattern("recurring:a", frequency=1)
        assert p1.pattern_id == p2.pattern_id
        assert p2.frequency == 2

    def test_pattern_stats(self, env):
        engine, mod, ids, ev_id = env
        mod.learning.record_pattern("recurring:b", frequency=2)
        mod.learning.record_pattern("recurring:c", frequency=3)
        stats = mod.learning.stats()
        assert stats["patterns_total"] == 2

    def test_pattern_is_not_a_fact(self, env):
        """Recording a pattern must never store world knowledge."""
        engine, mod, ids, ev_id = env
        mod.learning.record_pattern(
            "recurring:x", related_ids=[ids["apple"]])
        rows = [f for f in mod.facts.search(subject_id=ids["apple"])
                if f.predicate.startswith("recurring")]
        assert rows == []


class TestExtractionAttempts:
    def test_attempts_tracked(self, env):
        engine, mod, ids, ev_id = env
        mod.learning.record_extraction_attempt(
            success=True, source="unit-test")
        mod.learning.record_extraction_attempt(
            success=False, source="unit-test", detail="boom")
        stats = mod.learning.stats()
        assert stats["extraction_attempts"] == 2
        assert stats["extraction_successes"] == 1
