"""ClaimRegistry — structured claims, status transitions, history.

Claims are structured (subject/predicate/value/period) with a human
``text`` rendering.  Status changes go through explicit transition
rules; every change appends to the claim's history and only then emits
its event.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Mapping

from omar_data.versioning import content_hash

from .errors import (
    ClaimNotFoundError,
    ClaimTransitionError,
    ClaimValidationError,
)
from .models import (
    ClaimRecord,
    iso,
    now_utc,
    parse_timestamp,
)
from .store import EvidenceStore
from .types import (
    STATUS_TRANSITIONS,
    ClaimCategory,
    DerivationMethod,
    VerificationStatus,
)

__all__ = ["ClaimRegistry", "check_transition"]

_Emit = Callable[[str, Mapping[str, Any]], None] | None


def check_transition(
    current: VerificationStatus | str,
    new: VerificationStatus | str,
) -> None:
    """Raise :class:`ClaimTransitionError` on an illegal status edge."""
    cur = (current if isinstance(current, VerificationStatus)
           else VerificationStatus(current))
    nxt = new if isinstance(new, VerificationStatus) else \
        VerificationStatus(new)
    allowed = STATUS_TRANSITIONS.get(cur, frozenset())
    if nxt not in allowed:
        raise ClaimTransitionError(
            f"illegal claim status transition {cur.value} → {nxt.value}",
            context={"from": cur.value, "to": nxt.value,
                     "allowed": sorted(s.value for s in allowed)})


def claim_dedup_key(
    subject: str, predicate: str, value: str | None,
    period_start: datetime | None, period_end: datetime | None,
    text: str,
) -> str:
    """Deterministic identity for structurally identical claims."""
    return "clm-" + content_hash({
        "s": subject, "p": predicate, "v": value,
        "ps": iso(period_start), "pe": iso(period_end),
        "t": text.strip(),
    })[:40]


class ClaimRegistry:
    """Create, link and update :class:`ClaimRecord` rows."""

    def __init__(
        self,
        store: EvidenceStore,
        *,
        emit: _Emit = None,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._store = store
        self._emit = emit
        self._clock = clock

    # -- creation ----------------------------------------------------------
    def create(
        self,
        *,
        text: str,
        category: ClaimCategory | str,
        subject: str,
        predicate: str,
        claim_id: str | None = None,
        value: str | None = None,
        units: str | None = None,
        currency: str | None = None,
        period_start: datetime | str | None = None,
        period_end: datetime | str | None = None,
        derivation_method: DerivationMethod | str = (
            DerivationMethod.DETERMINISTIC),
        dependencies: tuple[str, ...] | list[str] = (),
        extraction: Mapping[str, Any] | None = None,
        supporting_ids: tuple[str, ...] | list[str] = (),
        contradicting_ids: tuple[str, ...] | list[str] = (),
    ) -> tuple[ClaimRecord, bool]:
        """Create a claim (idempotent for identical structure).

        Returns ``(claim, created)`` — ``created=False`` when an
        identical claim already exists.
        """
        cat = (category if isinstance(category, ClaimCategory)
               else ClaimCategory(str(category)))
        ps = (parse_timestamp(period_start, field_name="period_start")
              if period_start is not None else None)
        pe = (parse_timestamp(period_end, field_name="period_end")
              if period_end is not None else None)
        cid = claim_id or claim_dedup_key(
            subject, predicate, value, ps, pe, text)

        existing = self._store.get_claim(cid)
        if existing is not None:
            same = (
                existing.text == text
                and existing.category == cat
                and existing.subject == subject
                and existing.predicate == predicate
                and existing.value == value
                and existing.units == units
                and existing.currency == currency
            )
            if same:
                return existing, False
            raise ClaimValidationError(
                "claim_id already exists with different content",
                context={"claim_id": cid})

        claim = ClaimRecord(
            claim_id=cid,
            text=text,
            category=cat,
            subject=subject,
            predicate=predicate,
            created_at=self._clock(),
            derivation_method=(
                derivation_method if isinstance(derivation_method,
                                                DerivationMethod)
                else DerivationMethod(str(derivation_method))),
            value=value,
            units=units,
            currency=currency,
            period_start=ps,
            period_end=pe,
            supporting_ids=tuple(supporting_ids),
            contradicting_ids=tuple(contradicting_ids),
            dependencies=tuple(dependencies),
            extraction=dict(extraction) if extraction else None,
        )
        self._store.put_claim(claim, changed=False)
        if self._emit:
            self._emit("claim.created", {
                "claim_id": claim.claim_id,
                "category": claim.category.value,
                "subject": claim.subject,
                "predicate": claim.predicate,
                "derivation_method": claim.derivation_method.value,
            })
        return claim, True

    # -- reads -------------------------------------------------------------
    def get(self, claim_id: str) -> ClaimRecord:
        claim = self._store.get_claim(claim_id)
        if claim is None:
            raise ClaimNotFoundError(
                f"unknown claim {claim_id!r}",
                context={"claim_id": claim_id})
        return claim

    def try_get(self, claim_id: str) -> ClaimRecord | None:
        return self._store.get_claim(claim_id)

    def list(self, *, subject: str | None = None,
             status: str | None = None, category: str | None = None,
             limit: int = 500, offset: int = 0) -> list[ClaimRecord]:
        return self._store.list_claims(
            subject=subject, status=status, category=category,
            limit=limit, offset=offset)

    def revisions(self, claim_id: str) -> list[dict[str, Any]]:
        return self._store.revisions("claim", claim_id)

    # -- updates -----------------------------------------------------------
    def apply_assessment(
        self,
        claim_id: str,
        *,
        status: VerificationStatus | str,
        supporting_ids: list[str] | tuple[str, ...],
        contradicting_ids: list[str] | tuple[str, ...],
        confidence: Mapping[str, Any] | None,
        assessed_at: datetime | None = None,
        assessment_id: str = "",
    ) -> ClaimRecord:
        """Persist an assessment outcome on the claim.

        Transition is validated *before* the write; the event fires
        after the row is durable.
        """
        current = self.get(claim_id)
        new_status = (status if isinstance(status, VerificationStatus)
                      else VerificationStatus(str(status)))
        check_transition(current.verification_status, new_status)

        when = assessed_at or self._clock()
        changed_status = new_status != current.verification_status
        entry = {
            "version": current.version + 1,
            "status": new_status.value,
            "previous": current.verification_status.value,
            "at": iso(when),
            "assessment_id": assessment_id,
            "supporting": len(supporting_ids),
            "contradicting": len(contradicting_ids),
        }
        updated = ClaimRecord(
            claim_id=current.claim_id,
            text=current.text,
            category=current.category,
            subject=current.subject,
            predicate=current.predicate,
            created_at=current.created_at,
            derivation_method=current.derivation_method,
            value=current.value,
            units=current.units,
            currency=current.currency,
            period_start=current.period_start,
            period_end=current.period_end,
            evaluated_at=when,
            supporting_ids=tuple(supporting_ids),
            contradicting_ids=tuple(contradicting_ids),
            confidence=dict(confidence) if confidence else None,
            verification_status=new_status,
            dependencies=current.dependencies,
            version=current.version + 1,
            history=(*current.history, entry),
            extraction=current.extraction,
        )
        self._store.put_claim(updated, changed=True)
        if self._emit:
            self._emit("claim.assessed", {
                "claim_id": claim_id,
                "status": new_status.value,
                "assessment_id": assessment_id,
                "as_of": iso(when),
            })
            if changed_status:
                self._emit("claim.status_changed", {
                    "claim_id": claim_id,
                    "from": current.verification_status.value,
                    "to": new_status.value,
                })
            if new_status is VerificationStatus.VERIFIED:
                self._emit("claim.verified", {
                    "claim_id": claim_id,
                    "assessment_id": assessment_id,
                })
            if new_status in (VerificationStatus.DISPUTED,
                              VerificationStatus.CONTRADICTED):
                self._emit("claim.disputed", {
                    "claim_id": claim_id,
                    "status": new_status.value,
                    "contradicting": list(contradicting_ids),
                })
        return updated

    def add_dependency(self, claim_id: str, depends_on: str) -> ClaimRecord:
        current = self.get(claim_id)
        if depends_on == claim_id:
            raise ClaimValidationError(
                "a claim cannot depend on itself",
                context={"claim_id": claim_id})
        if depends_on in current.dependencies:
            return current
        if self._store.get_claim(depends_on) is None:
            raise ClaimNotFoundError(
                f"dependency claim {depends_on!r} not found",
                context={"claim_id": claim_id,
                         "depends_on": depends_on})
        from dataclasses import replace as dc_replace
        updated = dc_replace(
            current,
            dependencies=(*current.dependencies, depends_on),
            version=current.version + 1,
            history=(*current.history, {
                "version": current.version + 1,
                "change": "dependency added",
                "depends_on": depends_on,
                "at": iso(self._clock()),
            }),
        )
        self._store.put_claim(updated, changed=True)
        if self._emit:
            self._emit("claim.updated", {
                "claim_id": claim_id,
                "change": "dependency added",
                "depends_on": depends_on,
            })
        return updated

    def mark_reviewed(
        self, claim_id: str, *, reviewer: str, notes: str = ""
    ) -> ClaimRecord:
        """Record human/deterministic review of an AI extraction."""
        current = self.get(claim_id)
        if current.extraction is None:
            raise ClaimValidationError(
                "claim has no extraction metadata to review",
                context={"claim_id": claim_id})
        if not reviewer:
            raise ClaimValidationError(
                "reviewer is required",
                context={"claim_id": claim_id})
        from dataclasses import replace as dc_replace
        extraction = dict(current.extraction)
        extraction["reviewed"] = True
        extraction["reviewed_by"] = reviewer
        extraction["reviewed_at"] = iso(self._clock())
        extraction["review_notes"] = notes[:500]
        updated = dc_replace(
            current,
            extraction=extraction,
            version=current.version + 1,
            history=(*current.history, {
                "version": current.version + 1,
                "change": "extraction reviewed",
                "reviewer": reviewer,
                "at": iso(self._clock()),
            }),
        )
        self._store.put_claim(updated, changed=True)
        if self._emit:
            self._emit("claim.updated", {
                "claim_id": claim_id,
                "change": "extraction reviewed",
                "reviewer": reviewer,
            })
        return updated
