"""ClaimRegistry: creation idempotency, transitions, history, deps."""

from __future__ import annotations

import pytest

from evidence_utils import close, make_evidence_engine

from omar_evidence import (
    ClaimCategory,
    ClaimNotFoundError,
    ClaimTransitionError,
    ClaimValidationError,
    DerivationMethod,
    VerificationStatus,
)


def test_create_idempotent_for_identical_structure(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        a, created1 = mod.claims.create(
            text="Revenue grew in FY2025",
            category=ClaimCategory.FUNDAMENTAL,
            subject="equity:NASDAQ:AAPL",
            predicate="revenue_growth",
            value="0.05",
            period_start="2025-01-01T00:00:00+00:00",
            period_end="2025-12-31T00:00:00+00:00",
        )
        b, created2 = mod.claims.create(
            text="Revenue grew in FY2025",
            category=ClaimCategory.FUNDAMENTAL,
            subject="equity:NASDAQ:AAPL",
            predicate="revenue_growth",
            value="0.05",
            period_start="2025-01-01T00:00:00+00:00",
            period_end="2025-12-31T00:00:00+00:00",
        )
        assert created1 is True and created2 is False
        assert a.claim_id == b.claim_id
        assert len(mod.claims.list()) == 1
    finally:
        close(engine)


def test_same_id_different_content_rejected(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.claims.create(
            claim_id="clm-x", text="A", category=ClaimCategory.NEWS,
            subject="s", predicate="p")
        with pytest.raises(ClaimValidationError):
            mod.claims.create(
                claim_id="clm-x", text="B", category=ClaimCategory.NEWS,
                subject="s", predicate="p")
    finally:
        close(engine)


def test_status_change_history_and_events(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        claim, _ = mod.claims.create(
            text="x", category=ClaimCategory.PROVENANCE,
            subject="s", predicate="p")
        events: list[tuple[str, str]] = []
        engine.events.subscribe(
            "claim.status_changed",
            lambda e: events.append((e.get("from"), e.get("to"))))
        updated = mod.claims.apply_assessment(
            claim.claim_id,
            status=VerificationStatus.SUPPORTED,
            supporting_ids=["ev1"], contradicting_ids=[],
            confidence={"overall": 0.6})
        assert updated.verification_status is VerificationStatus.SUPPORTED
        assert updated.version == claim.version + 1
        assert updated.history[-1]["status"] == "supported"
        # second transition recorded too
        mod.claims.apply_assessment(
            claim.claim_id,
            status=VerificationStatus.DISPUTED,
            supporting_ids=["ev1"], contradicting_ids=["ev2"],
            confidence={"overall": 0.4})
        assert events == [("unverified", "supported"),
                          ("supported", "disputed")]
        assert len(mod.claims.revisions(claim.claim_id)) >= 3
    finally:
        close(engine)


def test_illegal_transition_raises(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        claim, _ = mod.claims.create(
            text="x", category=ClaimCategory.PROVENANCE,
            subject="s", predicate="p")
        mod.claims.apply_assessment(
            claim.claim_id, status=VerificationStatus.NOT_APPLICABLE,
            supporting_ids=[], contradicting_ids=[], confidence=None)
        with pytest.raises(ClaimTransitionError):
            mod.claims.apply_assessment(
                claim.claim_id, status=VerificationStatus.SUPPORTED,
                supporting_ids=[], contradicting_ids=[], confidence=None)
    finally:
        close(engine)


def test_claim_dependencies(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        base, _ = mod.claims.create(
            text="base", category=ClaimCategory.PROVENANCE,
            subject="s", predicate="p")
        derived, _ = mod.claims.create(
            text="derived", category=ClaimCategory.PROVENANCE,
            subject="s", predicate="q")
        updated = mod.claims.add_dependency(derived.claim_id,
                                            base.claim_id)
        assert base.claim_id in updated.dependencies
        # missing dependency rejected
        with pytest.raises(ClaimNotFoundError):
            mod.claims.add_dependency(derived.claim_id, "ghost")
        # self dependency rejected
        with pytest.raises(ClaimValidationError):
            mod.claims.add_dependency(derived.claim_id,
                                      derived.claim_id)
    finally:
        close(engine)


def test_ai_extraction_metadata_and_review(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        claim, _ = mod.claims.create(
            text="candidate", category=ClaimCategory.NEWS,
            subject="equity:NASDAQ:AAPL", predicate="announcement",
            derivation_method=DerivationMethod.AI_EXTRACTION,
            extraction={
                "provider_id": "mock", "model_id": "test-model",
                "prompt_version": "extract-v1",
                "executed_at": "2026-12-18T10:00:00+00:00",
                "input_evidence_ids": ["ev1"],
                "validation": {"valid": True, "errors": []},
                "reviewed": False, "reviewed_by": None,
            })
        assert claim.is_ai_extracted is True
        reviewed = mod.claims.mark_reviewed(
            claim.claim_id, reviewer="analyst-1", notes="checked")
        assert reviewed.extraction["reviewed"] is True
        assert reviewed.extraction["reviewed_by"] == "analyst-1"
        # reviewing a non-extraction claim fails
        plain, _ = mod.claims.create(
            text="plain", category=ClaimCategory.PROVENANCE,
            subject="s", predicate="p")
        with pytest.raises(ClaimValidationError):
            mod.claims.mark_reviewed(plain.claim_id, reviewer="x")
        with pytest.raises(ClaimValidationError):
            mod.claims.mark_reviewed(claim.claim_id, reviewer="")
    finally:
        close(engine)


def test_list_filters(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.claims.create(text="m1", category=ClaimCategory.MARKET_DATA,
                          subject="a", predicate="close")
        mod.claims.create(text="n1", category=ClaimCategory.NEWS,
                          subject="b", predicate="headline")
        assert len(mod.claims.list()) == 2
        assert len(mod.claims.list(
            category=ClaimCategory.NEWS.value)) == 1
        assert len(mod.claims.list(subject="a")) == 1
    finally:
        close(engine)


def test_missing_claim_raises(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        with pytest.raises(ClaimNotFoundError):
            mod.claims.get("nope")
    finally:
        close(engine)
