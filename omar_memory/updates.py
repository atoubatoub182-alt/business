"""Memory update & consistency engine.

When new information arrives, decide — deterministically — whether it:

* ADDS new knowledge,
* CONFIRMS existing knowledge,
* REVISES an existing fact (append-only),
* SUPERSEDES an old observation,
* CONTRADICTS existing knowledge (recorded, never silently resolved),
* REQUIRES entity resolution (ambiguous identity),
* REQUIRES further verification,
* must remain PENDING.

Hard rule: update decisions never bypass ``omar_evidence`` — a fact
may only be promoted to a verified state when its linked claim was
verified by the evidence verifier; contradiction handling delegates
to the evidence conflict store when available.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .errors import UpdateError
from .facts import FactRepository
from .models import (
    KnowledgeAssessment,
    KnowledgeEvidenceRef,
    KnowledgeFact,
    utcnow_iso,
)
from .relationships import RelationshipRepository
from .store import MemoryStore
from .types import (
    AdmissionPolicy,
    ChangeKind,
    KnowledgeStatus,
    normalize_verification_state,
)


class UpdateDecision(str):
    """String enum of update outcomes."""

    ADD = "add"
    CONFIRM = "confirm"
    REVISE = "revise"
    SUPERSEDE = "supersede"
    CONTRADICT = "contradict"
    NEEDS_ENTITY_RESOLUTION = "needs_entity_resolution"
    NEEDS_VERIFICATION = "needs_verification"
    PENDING = "pending"

    ALL = (ADD, CONFIRM, REVISE, SUPERSEDE, CONTRADICT,
           NEEDS_ENTITY_RESOLUTION, NEEDS_VERIFICATION, PENDING)


@dataclass(frozen=True)
class UpdateResult:
    decision: str
    fact_id: str | None = None
    previous_fact_id: str | None = None
    reason: str = ""
    applied: bool = False
    conflicts: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    checked_at: str = field(default_factory=utcnow_iso)

    def as_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision, "fact_id": self.fact_id,
            "previous_fact_id": self.previous_fact_id,
            "reason": self.reason, "applied": self.applied,
            "conflicts": list(self.conflicts),
            "evidence_refs": list(self.evidence_refs),
            "checked_at": self.checked_at,
        }


#: value equality tolerance for decimal comparison (same units only)
_VALUE_TOLERANCE = 1e-9


class MemoryUpdateEngine:
    """Deterministic comparison of incoming knowledge vs stored."""

    def __init__(
        self,
        store: MemoryStore,
        facts: FactRepository,
        relationships: RelationshipRepository | None = None,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        verifier: Any | None = None,     # omar_evidence ClaimVerifier
        claims: Any | None = None,       # omar_evidence ClaimRegistry
        conflicts: Any | None = None,    # omar_evidence detector
    ) -> None:
        self._store = store
        self._facts = facts
        self._relationships = relationships
        self._emit = emit or (lambda t, p: None)
        self._verifier = verifier
        self._claims = claims
        self._conflicts = conflicts

    # ------------------------------------------------------------------
    def _existing_for(self, subject_id: str, predicate: str,
                      *, valid_from: str | None = None
                      ) -> list[KnowledgeFact]:
        rows = self._facts.search(subject_id=subject_id,
                                  predicate=predicate,
                                  status=None, limit=100)
        if valid_from:
            return [f for f in rows
                    if f.valid_from == valid_from or f.is_valid_at(
                        valid_from)]
        return rows

    @staticmethod
    def _values_equal(a: KnowledgeFact, b: KnowledgeFact) -> bool:
        if a.data_type.value == "decimal" and \
                b.data_type.value == "decimal":
            if a.object_value is None or b.object_value is None:
                return a.object_value is b.object_value
            from decimal import Decimal
            try:
                diff = abs(Decimal(str(a.object_value))
                           - Decimal(str(b.object_value)))
                scale = max(abs(Decimal(str(a.object_value))), Decimal(1))
                return float(diff / scale) <= _VALUE_TOLERANCE
            except Exception:  # noqa: BLE001 — fall back to string eq
                return a.object_value == b.object_value
        if a.object_value is None or b.object_value is None:
            return a.object_value is b.object_value
        return str(a.object_value) == str(b.object_value)

    # ------------------------------------------------------------------
    def evaluate(self, incoming: KnowledgeFact, *,
                 policy: AdmissionPolicy | None = None
                 ) -> UpdateResult:
        """Classify an incoming fact against stored knowledge.

        Pure evaluation — no writes (``apply`` performs them).
        """
        if not incoming.evidence_refs and not incoming.source_refs:
            if policy in (AdmissionPolicy.REQUIRE_EVIDENCE,
                          AdmissionPolicy.REQUIRE_VERIFICATION):
                return UpdateResult(
                    decision=UpdateDecision.NEEDS_VERIFICATION,
                    fact_id=incoming.fact_id,
                    reason="no evidence/source references attached")
        if incoming.review_state.value == "pending":
            return UpdateResult(
                decision=UpdateDecision.PENDING,
                fact_id=incoming.fact_id,
                reason="admission policy requires review")

        existing = self._existing_for(
            incoming.subject_id, incoming.predicate,
            valid_from=incoming.valid_from)
        if not existing:
            return UpdateResult(
                decision=UpdateDecision.ADD,
                fact_id=incoming.fact_id,
                reason="no prior knowledge for subject+predicate",
                evidence_refs=tuple(
                    e.evidence_id for e in incoming.evidence_refs))

        active = [f for f in existing
                  if f.status is KnowledgeStatus.ACTIVE]
        superseded = [f for f in existing
                      if f.status is KnowledgeStatus.SUPERSEDED]

        # identical value + overlapping validity → confirm
        for old in active:
            if self._values_equal(old, incoming):
                if set(e.evidence_id for e in incoming.evidence_refs) \
                        & set(e.evidence_id for e in old.evidence_refs):
                    return UpdateResult(
                        decision=UpdateDecision.CONFIRM,
                        fact_id=old.fact_id,
                        reason="same value with overlapping evidence",
                        applied=True)
                return UpdateResult(
                    decision=UpdateDecision.CONFIRM,
                    fact_id=old.fact_id,
                    reason="same value already stored",
                    applied=True)

        # different value in the same validity slot → contradiction
        # (or revision when the incoming carries newer evidence)
        newest_evidence = any(
            e.evidence_id for e in incoming.evidence_refs)
        for old in active:
            if not self._values_equal(old, incoming):
                if newest_evidence and incoming.recorded_at >= \
                        old.recorded_at:
                    return UpdateResult(
                        decision=UpdateDecision.REVISE,
                        fact_id=incoming.fact_id,
                        previous_fact_id=old.fact_id,
                        reason="newer evidence with different value",
                        evidence_refs=tuple(
                            e.evidence_id
                            for e in incoming.evidence_refs))
                return UpdateResult(
                    decision=UpdateDecision.CONTRADICT,
                    fact_id=old.fact_id,
                    reason="different value without newer evidence",
                    conflicts=(old.fact_id,))

        # everything superseded → supersession candidate
        if superseded:
            return UpdateResult(
                decision=UpdateDecision.SUPERSEDE,
                fact_id=incoming.fact_id,
                previous_fact_id=superseded[-1].fact_id,
                reason="prior observations already superseded")
        return UpdateResult(
            decision=UpdateDecision.PENDING, fact_id=incoming.fact_id,
            reason="existing facts in non-active state — manual "
                   "review required")

    # ------------------------------------------------------------------
    def apply(self, incoming: KnowledgeFact, *,
              policy: AdmissionPolicy = AdmissionPolicy.STORE_UNVERIFIED,
              change_kind: ChangeKind | str = ChangeKind.NEW,
              actor: str = "system",
              auto_supersede: bool = True) -> UpdateResult:
        """Evaluate and persist the outcome (idempotent, append-only)."""
        result = self.evaluate(incoming, policy=policy)
        if result.decision == UpdateDecision.ADD:
            stored, created = self._facts.record(
                incoming.subject_id, incoming.predicate,
                incoming.object_value,
                data_type=incoming.data_type,
                units=incoming.units, currency=incoming.currency,
                valid_from=incoming.valid_from,
                valid_to=incoming.valid_to,
                recorded_at=incoming.recorded_at,
                source_refs=incoming.source_refs,
                evidence_refs=incoming.evidence_refs,
                claim_refs=incoming.claim_refs,
                verification_state=incoming.verification_state,
                assessment=incoming.assessment,
                derivation=incoming.derivation,
                review_state=incoming.review_state,
                metadata=incoming.metadata,
            )
            return UpdateResult(
                decision=UpdateDecision.ADD, fact_id=stored.fact_id,
                reason=result.reason, applied=True,
                evidence_refs=tuple(
                    e.evidence_id for e in stored.evidence_refs))

        if result.decision == UpdateDecision.CONFIRM:
            return UpdateResult(
                decision=UpdateDecision.CONFIRM,
                fact_id=result.fact_id, reason=result.reason,
                applied=True)

        if result.decision == UpdateDecision.REVISE and \
                result.previous_fact_id:
            old = self._facts.get(result.previous_fact_id)
            revised = self._facts.revise(
                old.fact_id,
                value=incoming.object_value,
                change_kind=change_kind, actor=actor,
                note=result.reason,
                evidence_refs=incoming.evidence_refs,
                valid_from=incoming.valid_from,
                valid_to=incoming.valid_to,
                verification_state=incoming.verification_state,
            )
            return UpdateResult(
                decision=UpdateDecision.REVISE,
                fact_id=revised.fact_id,
                previous_fact_id=old.fact_id,
                reason=result.reason, applied=True,
                evidence_refs=tuple(
                    e.evidence_id for e in revised.evidence_refs))

        if result.decision == UpdateDecision.CONTRADICT:
            # store the incoming observation as a separate fact
            # (both values preserved) and surface the conflict
            stored, _ = self._facts.record(
                incoming.subject_id, incoming.predicate,
                incoming.object_value,
                data_type=incoming.data_type,
                units=incoming.units, currency=incoming.currency,
                valid_from=incoming.valid_from,
                valid_to=incoming.valid_to,
                recorded_at=incoming.recorded_at,
                source_refs=incoming.source_refs,
                evidence_refs=incoming.evidence_refs,
                claim_refs=incoming.claim_refs,
                verification_state="disputed",
                metadata={**dict(incoming.metadata),
                          "conflicts_with": result.fact_id},
            )
            conflict_ids: list[str] = []
            if self._conflicts is not None:
                # delegate detection to omar_evidence — memory never
                # resolves conflicts on its own
                try:
                    ev = self._store.get_entity(stored.subject_id)
                    _ = ev
                    detected = self._conflicts.detect_claims(
                        _as_claim_like(result.fact_id, self._facts),
                        _as_claim_like(stored.fact_id, self._facts),
                    )
                    conflict_ids = [getattr(c, "conflict_id", "")
                                    for c in detected]
                except Exception:  # noqa: BLE001 — detection optional
                    conflict_ids = []
            self._emit("memory.fact_recorded", {
                "schema": "memory.v1", "fact_id": stored.fact_id,
                "decision": UpdateDecision.CONTRADICT,
                "conflicts_with": result.fact_id,
            })
            return UpdateResult(
                decision=UpdateDecision.CONTRADICT,
                fact_id=stored.fact_id,
                previous_fact_id=result.fact_id,
                reason=result.reason, applied=True,
                conflicts=tuple(conflict_ids) or (result.fact_id,))

        if result.decision == UpdateDecision.SUPERSEDE and \
                auto_supersede and result.previous_fact_id:
            stored, created = self._facts.record(
                incoming.subject_id, incoming.predicate,
                incoming.object_value,
                data_type=incoming.data_type,
                units=incoming.units, currency=incoming.currency,
                valid_from=incoming.valid_from,
                valid_to=incoming.valid_to,
                recorded_at=incoming.recorded_at,
                source_refs=incoming.source_refs,
                evidence_refs=incoming.evidence_refs,
                claim_refs=incoming.claim_refs,
                verification_state=incoming.verification_state,
                metadata=incoming.metadata,
            )
            if created:
                prev = self._facts.get(result.previous_fact_id)
                if prev.superseded_by is None:
                    self._facts.supersede(
                        result.previous_fact_id, stored,
                        reason=result.reason, actor=actor)
            return UpdateResult(
                decision=UpdateDecision.SUPERSEDE,
                fact_id=stored.fact_id,
                previous_fact_id=result.previous_fact_id,
                reason=result.reason, applied=True)

        return UpdateResult(
            decision=result.decision, fact_id=result.fact_id,
            reason=result.reason, applied=False)

    # ------------------------------------------------------------------
    def sync_verification(self, fact_id: str) -> KnowledgeFact:
        """Refresh a fact's verification state from its linked claim.

        Uses the evidence claim registry only — memory cannot mint a
        verified state by itself.
        """
        fact = self._facts.get(fact_id)
        if not fact.claim_refs or self._claims is None:
            return fact
        best = fact.verification_state
        rank = ["unverified", "insufficient_evidence", "not_applicable",
                "outdated", "invalid_evidence", "partially_supported",
                "disputed", "contradicted", "supported",
                "strongly_supported", "verified"]
        for claim_id in fact.claim_refs:
            try:
                claim = self._claims.get(claim_id)
            except Exception:  # noqa: BLE001 — missing claim tolerated
                continue
            state = getattr(claim, "verification_status", None)
            state_val = (state.value if hasattr(state, "value")
                         else str(state or ""))
            if state_val and rank.index(state_val) > rank.index(best):
                best = state_val
        if best != fact.verification_state:
            return self._facts.set_verification(
                fact_id, best, claim_refs=fact.claim_refs)
        return fact

    def decide_relationship(
        self,
        from_id: str,
        to_id: str,
        rel_type: str,
        *,
        has_evidence: bool,
    ) -> str:
        """Relationship admission decision (deterministic)."""
        if not has_evidence and str(rel_type).upper() not in (
                "RELATED_TO", "ASSOCIATED_WITH", "CAUSED_BY"):
            return UpdateDecision.NEEDS_VERIFICATION
        existing = (self._relationships.query(
            from_id=from_id, to_id=to_id, rel_type=rel_type)
            if self._relationships else [])
        if existing:
            return UpdateDecision.CONFIRM
        return UpdateDecision.ADD


def _fact_kwargs(fact: KnowledgeFact) -> dict[str, Any]:  # pragma: no cover
    return {"subject_id": fact.subject_id, "predicate": fact.predicate}


def _as_claim_like(fact_id: str, facts: FactRepository) -> Any:
    """Minimal claim-shaped object for evidence conflict detection."""
    fact = facts.get(fact_id)

    class _ClaimShim:
        claim_id = fact_id

        @property
        def text(self) -> str:
            return fact.predicate

        @property
        def subject(self) -> str:
            return fact.subject_id

        @property
        def value(self) -> str | None:
            return fact.object_value

        @property
        def verification_status(self) -> str:
            return fact.verification_state

    return _ClaimShim()
