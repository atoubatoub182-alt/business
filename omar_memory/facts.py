"""Fact repository — record, revise (append-only), supersede, search.

Invariants:

* a fact never loses its evidence/claim/source references — revisions
  snapshot the full previous state into ``memory_revisions``;
* verification states come from ``omar_evidence``'s vocabulary only;
* superseded facts stay queryable (status=superseded) with a link to
  the replacement;
* missing values stay ``None`` (never 0).
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from .errors import FactNotFoundError, FactStateError, FactValidationError
from .models import (
    ChangeKind,
    KnowledgeAssessment,
    KnowledgeDerivation,
    KnowledgeEvidenceRef,
    KnowledgeFact,
    KnowledgeRevision,
    KnowledgeSourceRef,
    utcnow_iso,
)
from .store import MemoryStore, MAX_PAGE
from .types import (
    AdmissionPolicy,
    ChangeKind as CK,
    FactDataType,
    KnowledgeStatus,
    ReviewState,
)


class FactRepository:
    """Durable fact memory with versioned updates."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda t, p: None)

    # -- create -----------------------------------------------------------
    def record(
        self,
        subject_id: str,
        predicate: str,
        value: Any = None,
        *,
        data_type: FactDataType | str = FactDataType.STRING,
        units: str | None = None,
        currency: str | None = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        recorded_at: str | None = None,
        source_refs: Sequence[KnowledgeSourceRef | Mapping[str, Any]] = (),
        evidence_refs: Sequence[Any] = (),
        claim_refs: Sequence[str] = (),
        verification_state: str = "unverified",
        assessment: KnowledgeAssessment | None = None,
        derivation: KnowledgeDerivation | None = None,
        review_state: ReviewState = ReviewState.NONE,
        metadata: Mapping[str, Any] | None = None,
    ) -> tuple[KnowledgeFact, bool]:
        """Record a fact (idempotent: identical content → same id,
        ``created=False``)."""
        try:
            fact = KnowledgeFact.create(
                subject_id, predicate, value,
                data_type=data_type, units=units, currency=currency,
                valid_from=valid_from, valid_to=valid_to,
                recorded_at=recorded_at,
                source_refs=_coerce_sources(source_refs),
                evidence_refs=_coerce_evidence(evidence_refs),
                claim_refs=tuple(str(c) for c in claim_refs),
                verification_state=verification_state,
                assessment=assessment, derivation=derivation,
                review_state=review_state, metadata=metadata,
            )
        except ValueError as exc:
            from .errors import FactValidationError
            raise FactValidationError(str(exc)) from exc
        stored, created = self._store.put_fact(fact)
        if created:
            self._emit("memory.fact_recorded", {
                "schema": "memory.v1", "fact_id": stored.fact_id,
                "subject_id": stored.subject_id,
                "predicate": stored.predicate,
                "verification_state": stored.verification_state,
                "has_evidence": bool(stored.evidence_refs),
            })
        return stored, created

    def get(self, fact_id: str) -> KnowledgeFact:
        fact = self._store.get_fact(fact_id)
        if fact is None:
            raise FactNotFoundError(
                f"fact not found: {fact_id}",
                context={"fact_id": fact_id})
        return fact

    def try_get(self, fact_id: str) -> KnowledgeFact | None:
        return self._store.get_fact(fact_id)

    # -- revise (append-only history) ------------------------------------
    def revise(
        self,
        fact_id: str,
        *,
        value: Any = ...,  # type: ignore[assignment]
        change_kind: ChangeKind | str = ChangeKind.CORRECTED,
        actor: str = "system",
        note: str | None = None,
        evidence_refs: Sequence[Any] | None = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        verification_state: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        recorded_at: str | None = None,
    ) -> KnowledgeFact:
        """Create a new version of the fact; the previous version is
        preserved as an append-only revision snapshot.

        Revising never drops evidence references: new evidence refs
        are *added* to the existing set unless explicitly replaced via
        ``metadata``.
        """
        fact = self.get(fact_id)
        if fact.status is KnowledgeStatus.SUPERSEDED and \
                fact.superseded_by:
            raise FactStateError(
                "superseded facts cannot be revised — record a new "
                "fact and supersede explicitly",
                context={"fact_id": fact_id,
                         "superseded_by": fact.superseded_by})
        changes: dict[str, Any] = {}
        if value is not ...:
            changes["object_value"] = (None if value is None
                                       else str(value))
        if evidence_refs is not None:
            merged = dict.fromkeys(
                [*fact.evidence_refs, *_coerce_evidence(evidence_refs)])
            changes["evidence_refs"] = tuple(merged)
        if valid_from is not None:
            from .models import iso as _iso
            changes["valid_from"] = _iso(valid_from,
                                         field_name="valid_from")
        if valid_to is not None:
            from .models import iso
            changes["valid_to"] = iso(valid_to,
                                      field_name="valid_to")
        if verification_state is not None:
            changes["verification_state"] = verification_state
        if metadata is not None:
            merged_meta = dict(fact.metadata)
            merged_meta.update(dict(metadata))
            changes["metadata"] = merged_meta
        if recorded_at is not None:
            from .models import iso as _iso
            changes["recorded_at"] = _iso(recorded_at,
                                          field_name="recorded_at")
        if not changes and recorded_at is None:
            return fact
        if not changes:
            # recorded_at-only change still versions the fact
            changes["recorded_at"] = fact.recorded_at

        # snapshot PREVIOUS state first (append-only guarantee)
        prev = fact.as_dict()
        revised = fact.revise(**changes)
        self._store.add_revision(KnowledgeRevision.create(
            "fact", fact_id, fact.version, change_kind, prev,
            changed_fields=tuple(sorted(changes.keys())),
            actor=actor, note=note,
            changed_at=changes.get("recorded_at"),
        ))
        stored, _ = self._store.put_fact(revised)
        self._emit("memory.fact_revised", {
            "schema": "memory.v1", "fact_id": fact_id,
            "version": stored.version,
            "change_kind": (change_kind.value
                            if isinstance(change_kind, ChangeKind)
                            else str(change_kind)),
            "actor": actor,
        })
        return stored

    def supersede(
        self,
        fact_id: str,
        replacement: KnowledgeFact,
        *,
        reason: str,
        actor: str = "system",
    ) -> tuple[KnowledgeFact, KnowledgeFact]:
        """Link ``fact_id`` → ``replacement`` without deleting the old
        observation (both remain queryable)."""
        fact = self.get(fact_id)
        if fact.status is KnowledgeStatus.SUPERSEDED and \
                fact.superseded_by:
            raise FactStateError(
                "fact already superseded",
                context={"fact_id": fact_id})
        if not reason or not str(reason).strip():
            raise FactValidationError("supersession reason required")
        if fact_id == replacement.fact_id:
            raise FactValidationError(
                "cannot supersede a fact with itself")
        self._store.add_revision(KnowledgeRevision.create(
            "fact", fact_id, fact.version,
            ChangeKind.SUPERSEDED if hasattr(ChangeKind, "SUPERSEDED")
            else ChangeKind.HISTORICAL_REVISION,
            fact.as_dict(),
            changed_fields=("status", "superseded_by"),
            actor=actor, note=reason,
        ))
        old = fact.revise(
            status=KnowledgeStatus.SUPERSEDED,
            superseded_by=replacement.fact_id,
            supersession_reason=str(reason),
        )
        stored_old, _ = self._store.put_fact(old)
        self._emit("memory.fact_superseded", {
            "schema": "memory.v1", "fact_id": fact_id,
            "replacement_id": replacement.fact_id,
            "reason": str(reason)[:200],
        })
        return stored_old, replacement

    def set_verification(self, fact_id: str, state: str, *,
                         assessment: KnowledgeAssessment | None = None,
                         claim_refs: Sequence[str] | None = None,
                         actor: str = "system") -> KnowledgeFact:
        """Update verification state — only with a state from the
        evidence vocabulary (``normalize_verification_state``)."""
        fact = self.get(fact_id)
        from .models import normalize_verification_state
        norm = normalize_verification_state(state)
        changes: dict[str, Any] = {"verification_state": norm}
        if assessment is not None:
            changes["assessment"] = assessment
        if claim_refs is not None:
            changes["claim_refs"] = tuple(str(c) for c in claim_refs)
        self._store.add_revision(KnowledgeRevision.create(
            "fact", fact_id, fact.version, CK.INTERPRETATION,
            fact.as_dict(), changed_fields=("verification_state",),
            actor=actor, note=f"verification → {norm}"))
        stored, _ = self._store.put_fact(fact.revise(**changes))
        self._emit("memory.fact_revised", {
            "schema": "memory.v1", "fact_id": fact_id,
            "version": stored.version, "change_kind": "interpretation",
            "verification_state": norm,
        })
        return stored

    def set_review(self, fact_id: str, state: ReviewState | str,
                   *, actor: str = "system") -> KnowledgeFact:
        fact = self.get(fact_id)
        rs = state if isinstance(state, ReviewState) \
            else ReviewState.coerce(str(state))
        stored, _ = self._store.put_fact(
            fact.revise(review_state=rs))
        self._emit("memory.fact_revised", {
            "schema": "memory.v1", "fact_id": fact_id,
            "version": stored.version, "change_kind": "interpretation",
            "review_state": rs.value,
        })
        return stored

    # -- queries ----------------------------------------------------------
    def search(
        self, *, subject_id: str | None = None,
        predicate: str | None = None,
        verification_state: str | None = None,
        status: str | None = KnowledgeStatus.ACTIVE.value,
        limit: int = 50, offset: int = 0,
    ) -> list[KnowledgeFact]:
        return self._store.list_facts(
            subject_id=subject_id, predicate=predicate,
            verification_state=verification_state, status=status,
            limit=min(int(limit), MAX_PAGE), offset=int(offset))

    def revisions(self, fact_id: str) -> list[KnowledgeRevision]:
        return self._store.list_revisions("fact", fact_id)

    def count(self, **kwargs: Any) -> int:
        return self._store.count_facts(**kwargs)

    def by_state(self) -> dict[str, int]:
        return self._store.counts_by("memory_facts",
                                     "verification_state")


def _coerce_sources(seq: Sequence[Any]) -> tuple[KnowledgeSourceRef, ...]:
    out = []
    for s in seq:
        if isinstance(s, KnowledgeSourceRef):
            out.append(s)
        elif isinstance(s, Mapping):
            out.append(KnowledgeSourceRef(**dict(s)))
        else:
            out.append(KnowledgeSourceRef(source_id=str(s)))
    return tuple(out)


def _coerce_evidence(seq: Sequence[Any]) -> tuple[KnowledgeEvidenceRef, ...]:
    out = []
    for e in seq:
        if isinstance(e, KnowledgeEvidenceRef):
            out.append(e)
        elif isinstance(e, Mapping):
            out.append(KnowledgeEvidenceRef(**dict(e)))
        else:
            out.append(KnowledgeEvidenceRef(evidence_id=str(e)))
    return tuple(out)
