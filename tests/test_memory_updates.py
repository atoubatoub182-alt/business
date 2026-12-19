"""Update engine: add/confirm/revise/supersede/contradict decisions."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import (
    AdmissionPolicy,
    ChangeKind,
    KnowledgeFact,
    KnowledgeStatus,
    FactDataType,
    UpdateDecision,
)


def incoming(subject, predicate, value, *, at, evidence=()):
    return KnowledgeFact.create(
        subject, predicate, value,
        data_type=FactDataType.DECIMAL,
        recorded_at=at,
        evidence_refs=tuple(
            {"evidence_id": e} if isinstance(e, str) else e
            for e in evidence))


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestEvaluate:
    def test_add_when_nothing_stored(self, env):
        _, mod, ids = env
        result = mod.updates.evaluate(
            incoming(ids["apple"], "financial.revenue", "100",
                     at=ts(-10), evidence=["ev-1"]))
        assert result.decision == UpdateDecision.ADD

    def test_confirm_same_value(self, env):
        _, mod, ids = env
        mod.record_fact(ids["apple"], "financial.revenue", "100",
                        data_type=FactDataType.DECIMAL,
                        evidence_refs=[{"evidence_id": "ev-1"}])
        result = mod.updates.evaluate(
            incoming(ids["apple"], "financial.revenue", "100",
                     at=ts(-5), evidence=["ev-2"]))
        assert result.decision == UpdateDecision.CONFIRM
        assert result.applied is True

    def test_revise_with_newer_evidence(self, env):
        _, mod, ids = env
        mod.record_fact(ids["apple"], "financial.revenue", "100",
                        data_type=FactDataType.DECIMAL,
                        evidence_refs=[{"evidence_id": "ev-1"}],
                        recorded_at=ts(-100))
        result = mod.updates.evaluate(
            incoming(ids["apple"], "financial.revenue", "105",
                     at=ts(-10), evidence=["ev-2"]))
        assert result.decision == UpdateDecision.REVISE
        assert result.previous_fact_id is not None

    def test_contradict_without_newer_evidence(self, env):
        _, mod, ids = env
        mod.record_fact(ids["apple"], "financial.revenue", "100",
                        data_type=FactDataType.DECIMAL,
                        evidence_refs=[{"evidence_id": "ev-1"}],
                        recorded_at=ts(-10))
        result = mod.updates.evaluate(
            incoming(ids["apple"], "financial.revenue", "999",
                     at=ts(-50), evidence=["ev-old"]))
        assert result.decision == UpdateDecision.CONTRADICT

    def test_needs_verification_policy_no_evidence(self, env):
        _, mod, ids = env
        result = mod.updates.evaluate(
            incoming(ids["apple"], "p", "1", at=ts(-10)),
            policy=AdmissionPolicy.REQUIRE_EVIDENCE)
        assert result.decision == UpdateDecision.NEEDS_VERIFICATION

    def test_pending_review_flag(self, env):
        _, mod, ids = env
        f = KnowledgeFact.create(ids["apple"], "p", "1",
                                 review_state="pending")
        result = mod.updates.evaluate(
            f, policy=AdmissionPolicy.REQUIRE_REVIEW)
        assert result.decision == UpdateDecision.PENDING


class TestApply:
    def test_apply_add(self, env):
        _, mod, ids = env
        result = mod.updates.apply(
            incoming(ids["apple"], "financial.debt", "50",
                     at=ts(-10), evidence=["ev-1"]))
        assert result.decision == UpdateDecision.ADD
        assert result.applied is True
        assert mod.facts.get(result.fact_id) is not None

    def test_apply_revise_keeps_history(self, env):
        _, mod, ids = env
        old, _ = mod.record_fact(
            ids["apple"], "financial.revenue", "100",
            data_type=FactDataType.DECIMAL,
            evidence_refs=[{"evidence_id": "ev-1"}],
            recorded_at=ts(-100))
        result = mod.updates.apply(
            incoming(ids["apple"], "financial.revenue", "105",
                     at=ts(-10), evidence=["ev-2"]),
            change_kind=ChangeKind.SOURCE_CORRECTION)
        assert result.decision == UpdateDecision.REVISE
        assert result.applied is True
        # old value still in history
        revs = mod.facts.revisions(old.fact_id)
        assert revs[0].snapshot["object_value"] == "100"
        # current fact has new value
        current = mod.facts.get(old.fact_id)
        assert current.object_value == "105"

    def test_apply_contradict_preserves_both(self, env):
        _, mod, ids = env
        a, _ = mod.record_fact(
            ids["apple"], "financial.revenue", "100",
            data_type=FactDataType.DECIMAL,
            evidence_refs=[{"evidence_id": "ev-1"}],
            recorded_at=ts(-10))
        result = mod.updates.apply(
            incoming(ids["apple"], "financial.revenue", "999",
                     at=ts(-50), evidence=["ev-old"]))
        assert result.decision == UpdateDecision.CONTRADICT
        assert result.applied is True
        # both values survive
        rows = mod.facts.search(subject_id=ids["apple"],
                                predicate="financial.revenue",
                                status=None)
        values = {r.object_value for r in rows}
        assert "100" in values and "999" in values
        disputed = mod.facts.search(
            subject_id=ids["apple"],
            verification_state="disputed", status=None)
        assert len(disputed) == 1

    def test_apply_supersede(self, env):
        _, mod, ids = env
        old, _ = mod.record_fact(
            ids["apple"], "gdp_forecast", "2.0",
            data_type=FactDataType.DECIMAL,
            evidence_refs=[{"evidence_id": "ev-1"}])
        # mark the old observation superseded (history preserved)
        stale = old.revise(status=KnowledgeStatus.SUPERSEDED)
        mod.facts._store.put_fact(stale)
        result = mod.updates.apply(
            incoming(ids["apple"], "gdp_forecast", "2.4",
                     at=ts(-10), evidence=["ev-2"]))
        assert result.decision == UpdateDecision.SUPERSEDE
        assert result.applied is True
        assert result.previous_fact_id == old.fact_id

    def test_apply_confirm_is_idempotent(self, env):
        _, mod, ids = env
        mod.record_fact(ids["apple"], "financial.eps", "6.11",
                        data_type=FactDataType.DECIMAL,
                        evidence_refs=[{"evidence_id": "ev-1"}])
        r1 = mod.updates.apply(
            incoming(ids["apple"], "financial.eps", "6.11",
                     at=ts(-5), evidence=["ev-1"]))
        r2 = mod.updates.apply(
            incoming(ids["apple"], "financial.eps", "6.11",
                     at=ts(-5), evidence=["ev-1"]))
        assert r1.decision == UpdateDecision.CONFIRM
        assert r2.decision == UpdateDecision.CONFIRM
        assert len(mod.facts.search(subject_id=ids["apple"],
                                    predicate="financial.eps",
                                    status=None)) == 1


class TestVerificationSync:
    def test_sync_from_claim_status(self, env):
        engine, mod, ids = env
        claims = engine.get_service("claims.registry")
        claim, _ = claims.create(
            text="x", category="market_data",
            subject=ids["apple"], predicate="close",
            value="100")
        f, _ = mod.record_fact(ids["apple"], "close", "100",
                               claim_refs=[claim.claim_id])
        # mark claim verified through evidence module
        from omar_evidence import VerificationStatus
        claims.apply_assessment(
            claim.claim_id, status=VerificationStatus.VERIFIED,
            supporting_ids=("ev-1",), contradicting_ids=(),
            confidence={"overall": 0.9})
        f2 = mod.updates.sync_verification(f.fact_id)
        assert f2.verification_state == "verified"

    def test_sync_without_claims_noop(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "p", "1")
        f2 = mod.updates.sync_verification(f.fact_id)
        assert f2.verification_state == "unverified"


class TestRelationshipDecisions:
    def test_no_evidence_significant_needs_verification(self, env):
        _, mod, ids = env
        d = mod.updates.decide_relationship(
            ids["apple"], ids["nasdaq"], "OWNS", has_evidence=False)
        assert d == UpdateDecision.NEEDS_VERIFICATION

    def test_existing_confirms(self, env):
        _, mod, ids = env
        mod.record_relationship(ids["apple"], ids["nasdaq"],
                                "LISTED_ON", evidence_refs=["ev-1"])
        d = mod.updates.decide_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            has_evidence=True)
        assert d == UpdateDecision.CONFIRM

    def test_new_with_evidence_adds(self, env):
        _, mod, ids = env
        d = mod.updates.decide_relationship(
            ids["apple"], ids["wire"], "SUPPLIES", has_evidence=True)
        assert d == UpdateDecision.ADD
