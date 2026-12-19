"""Controlled knowledge learning — explicit admission policies.

Guarantees:

* repeated AI statements never become facts (assertion counts are
  metadata only — never credibility);
* repeated unverified claims never gain standing automatically;
* repeated source copies never count as independent evidence
  (independence comes from ``omar_evidence``);
* promotion to verified state only through the evidence verifier;
* correlation ≠ causation: derived conclusions keep their
  assumptions and methodology (``KnowledgeDerivation``);
* learning never bypasses ``omar_evidence``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .errors import AdmissionRejectedError, LearningError
from .facts import FactRepository
from .ingestion import KnowledgeIngestionPipeline
from .models import (
    KnowledgeDerivation,
    KnowledgeEvidenceRef,
    KnowledgeFact,
    utcnow_iso,
)
from .relationships import RelationshipRepository
from .store import MemoryStore
from .types import AdmissionPolicy, ReviewState


@dataclass(frozen=True)
class AdmissionOutcome:
    policy: str
    accepted: bool
    stored_id: str | None = None
    reason: str = ""
    assertion_count: int = 1
    review_state: str | None = None
    checked_at: str = field(default_factory=utcnow_iso)

    def as_dict(self) -> dict[str, Any]:
        return {
            "policy": self.policy, "accepted": self.accepted,
            "stored_id": self.stored_id, "reason": self.reason,
            "assertion_count": self.assertion_count,
            "review_state": self.review_state,
            "checked_at": self.checked_at,
        }


@dataclass(frozen=True)
class LearningPattern:
    """A recurring structure observed in stored knowledge.

    Patterns are *observations about the knowledge base*, never
    facts about the world — recording one never verifies anything.
    """
    pattern_id: str
    pattern_type: str
    frequency: int
    entity_type: str | None = None
    related_ids: tuple[str, ...] = ()
    confidence: float = 0.0
    first_seen: str = field(default_factory=utcnow_iso)
    last_seen: str = field(default_factory=utcnow_iso)

    def as_dict(self) -> dict[str, Any]:
        return {"pattern_id": self.pattern_id,
                "pattern_type": self.pattern_type,
                "frequency": self.frequency,
                "entity_type": self.entity_type,
                "related_ids": list(self.related_ids),
                "confidence": self.confidence,
                "first_seen": self.first_seen,
                "last_seen": self.last_seen}


class MemoryLearningService:
    """Admission-controlled learning loop for durable knowledge."""

    def __init__(
        self,
        store: MemoryStore,
        facts: FactRepository,
        relationships: RelationshipRepository,
        ingestion: KnowledgeIngestionPipeline,
        *,
        verifier: Any | None = None,
        claims: Any | None = None,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        default_policy: AdmissionPolicy = AdmissionPolicy.REQUIRE_EVIDENCE,
    ) -> None:
        self._store = store
        self._facts = facts
        self._relationships = relationships
        self._ingestion = ingestion
        self._verifier = verifier
        self._claims = claims
        self._emit = emit or (lambda t, p: None)
        self._default_policy = default_policy
        # assertion counts: metadata only, NEVER credibility
        self._assertions: dict[str, int] = {}
        self._extraction_attempts: list[dict[str, Any]] = []
        self._gaps: list[dict[str, Any]] = []
        self._patterns: list[LearningPattern] = []

    # ------------------------------------------------------------------
    def admission_policy(self, kind: str) -> AdmissionPolicy:
        return self._ingestion.policy_for(kind)

    def set_admission_policy(self, kind: str,
                             policy: AdmissionPolicy | str) -> None:
        self._ingestion.set_policy(kind, policy)

    # ------------------------------------------------------------------
    def learn_fact(
        self,
        subject_id: str,
        predicate: str,
        value: Any,
        *,
        policy: AdmissionPolicy | str | None = None,
        evidence_refs: Sequence[Any] = (),
        source_refs: Sequence[Any] = (),
        claim_refs: Sequence[str] = (),
        derivation: KnowledgeDerivation | None = None,
        review_state: ReviewState = ReviewState.NONE,
        **fact_kwargs: Any,
    ) -> AdmissionOutcome:
        """Attempt to learn a fact under an explicit admission policy."""
        pol = (self._default_policy if policy is None
               else (policy if isinstance(policy, AdmissionPolicy)
                     else AdmissionPolicy.coerce(str(policy))))
        if pol is AdmissionPolicy.REJECT:
            return AdmissionOutcome(
                policy=pol.value, accepted=False,
                reason="admission policy rejects this candidate")
        if pol is AdmissionPolicy.TASK_CONTEXT_ONLY:
            return AdmissionOutcome(
                policy=pol.value, accepted=False,
                reason="kept in temporary task context only — not "
                       "durable knowledge")

        has_evidence = bool(evidence_refs) or bool(source_refs)
        if pol in (AdmissionPolicy.REQUIRE_EVIDENCE,
                   AdmissionPolicy.REQUIRE_VERIFICATION) \
                and not has_evidence:
            return AdmissionOutcome(
                policy=pol.value, accepted=False,
                reason="policy requires evidence or source references")

        rs = review_state
        if pol is AdmissionPolicy.REQUIRE_REVIEW and \
                rs is ReviewState.NONE:
            rs = ReviewState.PENDING
        if pol is AdmissionPolicy.STORE_IMMEDIATELY:
            rs = ReviewState.NONE
        if pol is AdmissionPolicy.STORE_UNVERIFIED and \
                rs is ReviewState.NONE:
            rs = ReviewState.NONE

        fact = KnowledgeFact.create(
            subject_id, predicate, value,
            evidence_refs=tuple(_ev(e) for e in evidence_refs),
            source_refs=tuple(_ev_src(s) for s in source_refs),
            claim_refs=tuple(str(c) for c in claim_refs),
            derivation=derivation,
            review_state=rs,
            verification_state="unverified",
            **fact_kwargs)
        stored, created = self._facts.record(
            subject_id, predicate, fact.object_value,
            data_type=fact.data_type, units=fact.units,
            currency=fact.currency, valid_from=fact.valid_from,
            valid_to=fact.valid_to,
            evidence_refs=fact.evidence_refs,
            source_refs=fact.source_refs,
            claim_refs=fact.claim_refs,
            derivation=fact.derivation, review_state=fact.review_state,
            verification_state=fact.verification_state,
            assessment=fact.assessment,
            metadata=fact.metadata)

        count = self._count_assertion(stored.fact_id)
        outcome = AdmissionOutcome(
            policy=pol.value, accepted=True,
            stored_id=stored.fact_id,
            reason=("stored" if created else
                    "identical fact already stored (idempotent)"),
            assertion_count=count,
            review_state=stored.review_state.value)
        if pol is AdmissionPolicy.REQUIRE_VERIFICATION:
            # verification through the evidence verifier only
            promoted = self._verify_via_evidence(stored)
            outcome = AdmissionOutcome(
                policy=pol.value, accepted=True,
                stored_id=promoted.fact_id,
                reason=f"verification_state={promoted.verification_state}",
                assertion_count=count,
                review_state=promoted.review_state.value)
        return outcome

    def _count_assertion(self, fact_id: str) -> int:
        self._assertions[fact_id] = self._assertions.get(fact_id, 0) + 1
        return self._assertions[fact_id]

    def assertion_count(self, fact_id: str) -> int:
        """Raw repetition count — metadata only, never credibility."""
        return self._assertions.get(fact_id, 0)

    # ------------------------------------------------------------------
    def _verify_via_evidence(self, fact: KnowledgeFact) -> KnowledgeFact:
        """Promote only through ``omar_evidence`` verification."""
        if self._verifier is None or self._claims is None:
            return fact
        if not fact.evidence_refs:
            return fact
        if not fact.claim_refs:
            # build a claim from the fact and verify it
            try:
                claim, _ = self._claims.create(
                    text=f"{fact.subject_id} {fact.predicate}="
                         f"{fact.object_value}",
                    category="market_data" if fact.predicate.startswith(
                        ("close", "price", "market")) else "fundamental",
                    subject=fact.subject_id,
                    predicate=fact.predicate,
                    value=fact.object_value,
                    currency=fact.currency)
            except Exception:  # noqa: BLE001 — claim creation optional
                return fact
            try:
                assessment = self._verifier.verify(
                    claim, evidence_ids=[
                        e.evidence_id for e in fact.evidence_refs])
            except Exception:  # noqa: BLE001 — verification optional
                return fact
            state = (assessment.status.value
                     if hasattr(assessment.status, "value")
                     else str(assessment.status))
            return self._facts.set_verification(
                fact.fact_id, state, claim_refs=(claim.claim_id,))
        # already has claims — refresh from their status
        from .updates import MemoryUpdateEngine
        engine = MemoryUpdateEngine(
            self._store, self._facts, self._relationships,
            verifier=self._verifier, claims=self._claims)
        return engine.sync_verification(fact.fact_id)

    def learn_entity_candidate(
        self, name: str, entity_type: str, **kwargs: Any
    ) -> dict[str, Any]:
        """AI/user-suggested entity → resolution, never auto-merge."""
        from .resolution import EntityResolutionService
        res = getattr(self._ingestion, "_resolution", None)
        if res is None:
            raise LearningError("resolution service unavailable")
        outcome = res.resolve(name, entity_type=entity_type,
                              create_if_missing=False, **kwargs)
        return outcome.as_dict()

    def learn_relationship(
        self, from_id: str, to_id: str, rel_type: str, *,
        evidence_refs: Sequence[Any] = (),
        source_refs: Sequence[Any] = (),
        policy: AdmissionPolicy | str | None = None,
    ) -> AdmissionOutcome:
        pol = (AdmissionPolicy.REQUIRE_EVIDENCE if policy is None
               else (policy if isinstance(policy, AdmissionPolicy)
                     else AdmissionPolicy.coerce(str(policy))))
        if pol is AdmissionPolicy.REJECT:
            return AdmissionOutcome(policy=pol.value, accepted=False,
                                   reason="policy rejects relationship")
        if pol in (AdmissionPolicy.REQUIRE_EVIDENCE,
                   AdmissionPolicy.REQUIRE_VERIFICATION) \
                and not evidence_refs and not source_refs:
            return AdmissionOutcome(
                policy=pol.value, accepted=False,
                reason="policy requires evidence/source references")
        try:
            rel, created = self._relationships.record(
                from_id, to_id, rel_type,
                evidence_refs=evidence_refs,
                source_refs=source_refs)
        except Exception as exc:  # noqa: BLE001 — reported honestly
            return AdmissionOutcome(policy=pol.value, accepted=False,
                                   reason=str(exc)[:300])
        return AdmissionOutcome(
            policy=pol.value, accepted=True, stored_id=rel.rel_id,
            reason="created" if created else "already stored")

    # ------------------------------------------------------------------
    def record_extraction_attempt(self, *, success: bool,
                                  source: str, detail: str = "") -> None:
        """Log AI/deterministic extraction attempts (successes and
        failures) for observability."""
        self._extraction_attempts.append({
            "at": utcnow_iso(), "success": bool(success),
            "source": source, "detail": detail[:300]})
        if len(self._extraction_attempts) > 500:
            del self._extraction_attempts[:100]

    def detect_gaps(self, subject_id: str) -> list[dict[str, Any]]:
        """Missing predicates relative to common financial fields —
        knowledge gaps surfaced, never silently filled."""
        expected = (
            "financial.revenue", "financial.net_income",
            "financial.total_assets", "leadership.ceo",
            "classification.sector",
        )
        have = {f.predicate for f in self._facts.search(
            subject_id=subject_id, limit=500)}
        gaps = [{"subject_id": subject_id, "missing_predicate": p,
                 "detected_at": utcnow_iso()}
                for p in expected if p not in have]
        self._gaps.extend(gaps)
        if gaps:
            self._emit("memory.knowledge_gap_detected", {
                "schema": "memory.v1", "subject_id": subject_id,
                "missing": [g["missing_predicate"] for g in gaps],
            })
        return gaps

    def record_pattern(
        self,
        pattern_type: str,
        *,
        frequency: int = 1,
        entity_type: str | None = None,
        related_ids: Sequence[str] = (),
        confidence: float = 0.0,
    ) -> LearningPattern:
        """Record a recurring structure (bounded, in-memory).

        A pattern is an observation about the knowledge base, never
        a fact about the world; repetition never verifies anything.
        """
        from .models import content_hash
        pid = "lp-" + content_hash({
            "t": str(pattern_type),
            "e": str(entity_type),
            "r": sorted(str(x) for x in related_ids)})[:24]
        for existing in self._patterns:
            if existing.pattern_id == pid:
                import dataclasses
                updated = dataclasses.replace(
                    existing,
                    frequency=existing.frequency + int(frequency),
                    last_seen=utcnow_iso())
                self._patterns.remove(existing)
                self._patterns.append(updated)
                return updated
        pat = LearningPattern(
            pattern_id=pid, pattern_type=str(pattern_type)[:120],
            frequency=max(1, int(frequency)),
            entity_type=entity_type,
            related_ids=tuple(str(r) for r in related_ids),
            confidence=min(max(float(confidence), 0.0), 1.0))
        self._patterns.append(pat)
        if len(self._patterns) > 500:
            del self._patterns[:100]
        return pat

    def review_queue(self, *, limit: int = 100) -> list[KnowledgeFact]:
        """Facts parked for human review (never auto-promoted)."""
        out: list[KnowledgeFact] = []
        for f in self._facts.search(limit=500):
            if f.review_state == ReviewState.PENDING:
                out.append(f)
                if len(out) >= min(int(limit), 200):
                    break
        return out

    def stats(self) -> dict[str, Any]:
        return {
            "tracked_assertions": len(self._assertions),
            "patterns_total": len(self._patterns),
            "patterns_recorded": len(self._patterns),
            "extraction_attempts": len(self._extraction_attempts),
            "extraction_successes": sum(
                1 for a in self._extraction_attempts if a["success"]),
            "gaps_detected": len(self._gaps),
            "default_policy": self._default_policy.value,
            "note": ("assertion counts are metadata — repetition "
                     "never increases credibility"),
        }


def _ev(e: Any) -> KnowledgeEvidenceRef:
    if isinstance(e, KnowledgeEvidenceRef):
        return e
    if isinstance(e, Mapping):
        return KnowledgeEvidenceRef(**dict(e))
    return KnowledgeEvidenceRef(evidence_id=str(e))


def _ev_src(s: Any) -> Any:
    from .models import KnowledgeSourceRef
    if isinstance(s, KnowledgeSourceRef):
        return s
    if isinstance(s, Mapping):
        return KnowledgeSourceRef(**dict(s))
    return KnowledgeSourceRef(source_id=str(s))
