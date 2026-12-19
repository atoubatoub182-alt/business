"""Contradiction detection and conflict lifecycle.

Comparability is checked *first*: different currencies, units,
periods, adjustment bases or accounting definitions explain apparent
disagreements and never become conflicts.  Genuine conflicts are
preserved forever with competing evidence intact — resolution adds an
explanation, it never deletes history.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping

from omar_data.versioning import content_hash

from .domain import DomainValidatorRegistry, default_validators
from .errors import ConflictNotFoundError, ConflictStateError
from .models import ConflictRecord, EvidenceRecord, iso, now_utc
from .store import EvidenceStore
from .types import (
    CONFLICT_TRANSITIONS,
    ClaimCategory,
    ConflictCategory,
    ConflictSeverity,
    ConflictState,
    EvidenceType,
)

__all__ = ["ConflictDetector", "ConflictResolver", "DOCUMENTED_RULES"]

_Emit = Callable[[str, Mapping[str, Any]], None] | None

#: Auto-resolution rules — explicit, documented, and never silent:
#: applying one leaves an explanation + rule id on the conflict.
DOCUMENTED_RULES: dict[str, str] = {
    "revision-supersedes-v1": (
        "A newer revision of the same observation supersedes the "
        "earlier value; both values remain preserved and linked."
    ),
    "duplicate-collapsed-v1": (
        "Both entries are duplicate copies of one observation "
        "(identical fingerprint/URL); retained as duplicates, not "
        "independent confirmations."
    ),
}


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def extract_value(ev: EvidenceRecord) -> Decimal | None:
    p = ev.payload
    for key in ("value", "close", "price", "amount", "observation"):
        if key in p and p[key] is not None:
            d = _dec(p[key])
            if d is not None:
                return d
    return None


def relative_diff(a: Decimal, b: Decimal) -> float:
    if a == 0 and b == 0:
        return 0.0
    denom = max(abs(a), abs(b))
    if denom == 0:
        return 0.0
    return float(abs(a - b) / denom)


def _entry(ev: EvidenceRecord, value: Decimal | None) -> dict[str, Any]:
    return {
        "evidence_id": ev.evidence_id,
        "source_id": ev.source_id,
        "provider_id": ev.provider_id,
        "value": str(value) if value is not None else None,
        "currency": ev.currency,
        "units": ev.units,
        "published_at": iso(ev.published_at),
        "acquired_at": iso(ev.acquired_at),
        "reporting_period": ev.reporting_period,
        "adjusted": bool(ev.payload.get("adjusted", False)),
        "version": ev.version,
    }


class ConflictDetector:
    """Detect comparable disagreements between evidence and claims."""

    def __init__(
        self,
        store: EvidenceStore,
        *,
        validators: DomainValidatorRegistry | None = None,
        emit: _Emit = None,
        clock: Callable[[], datetime] = now_utc,
        min_relative_spread: float = 0.0,   # any difference counts
    ) -> None:
        self._store = store
        self._validators = validators or default_validators()
        self._emit = emit
        self._clock = clock
        self._min_spread = max(0.0, float(min_relative_spread))

    # -- value extraction helpers -----------------------------------------
    def _comparability(self, a: EvidenceRecord, b: EvidenceRecord):
        return self._validators.comparability(a, b)

    def _category_for(
        self, a: EvidenceRecord, b: EvidenceRecord, comp: Any
    ) -> ConflictCategory:
        revised = (
            a.payload.get("revised") or b.payload.get("revised")
            or a.payload.get("revision_of") or b.payload.get("revision_of")
            or a.payload.get("supersedes") or b.payload.get("supersedes"))
        if revised:
            return ConflictCategory.REVISION
        if a.evidence_type in (EvidenceType.NEWS_METADATA,):
            return ConflictCategory.STATEMENT_CONFLICT
        return ConflictCategory.VALUE_MISMATCH

    def _severity(self, spread: float) -> ConflictSeverity:
        if spread > 0.05:
            return ConflictSeverity.HIGH
        if spread > 0.01:
            return ConflictSeverity.MEDIUM
        return ConflictSeverity.LOW

    # -- detection ---------------------------------------------------------
    def detect_for_evidence(
        self, record: EvidenceRecord, *, limit: int = 50
    ) -> list[ConflictRecord]:
        """Compare ``record`` against stored peers; open conflicts."""
        candidates = self._store.query_evidence(
            evidence_type=record.evidence_type.value,
            instrument_id=record.instrument_id,
            limit=limit,
        )
        found: list[ConflictRecord] = []
        for other in candidates:
            if other.evidence_id == record.evidence_id:
                continue
            conflict = self._compare_pair(record, other)
            if conflict is not None:
                found.append(conflict)
        return found

    def _compare_pair(
        self, a: EvidenceRecord, b: EvidenceRecord
    ) -> ConflictRecord | None:
        comp = self._comparability(a, b)
        if not comp.comparable:
            return None  # differences are explained by comparability
        va, vb = extract_value(a), extract_value(b)
        statement_a = a.payload.get("statement")
        statement_b = b.payload.get("statement")
        is_dup = bool(comp.factors.get("duplicate")) or bool(
            comp.factors.get("duplicate_url")) or bool(
            comp.factors.get("duplicate_headline"))

        if va is not None and vb is not None:
            if va == vb:
                return None
            spread = relative_diff(va, vb)
            if spread < self._min_spread:
                return None
            category = self._category_for(a, b, comp)
            severity = self._severity(spread)
        elif statement_a is not None and statement_b is not None:
            if str(statement_a).strip() == str(statement_b).strip():
                return None
            spread = 0.0
            category = ConflictCategory.STATEMENT_CONFLICT
            severity = ConflictSeverity.MEDIUM
        elif is_dup:
            return None  # duplicates are graph edges, not conflicts
        else:
            # comparable but no conflict-producing fields → nothing
            return None

        pair_key = content_hash({
            "ids": sorted([a.evidence_id, b.evidence_id]),
            "metric": str(va) if va is not None else "statement",
        })
        conflict_id = f"conf-{pair_key[:32]}"
        existing = self._store.get_conflict(conflict_id)
        if existing is not None:
            return existing

        now = self._clock()
        subject = a.instrument_id or a.payload.get("subject") \
            or a.evidence_id
        conflict = ConflictRecord(
            conflict_id=conflict_id,
            category=category,
            severity=severity,
            state=ConflictState.OPEN,
            subject=str(subject),
            detected_at=now,
            metric=str(a.payload.get("metric") or a.payload.get("interval")
                       or "value"),
            period=a.reporting_period or str(a.payload.get("period") or ""),
            comparability=comp.as_dict(),
            competing_evidence=(
                _entry(a, va), _entry(b, vb),
            ),
            updated_at=now,
        )
        written = self._store.put_conflict(conflict)
        if written and self._emit:
            self._emit("conflict.detected", {
                "conflict_id": conflict.conflict_id,
                "category": conflict.category.value,
                "severity": conflict.severity.value,
                "subject": conflict.subject,
                "competing_evidence": [
                    e["evidence_id"] for e in conflict.competing_evidence],
                "spread": round(spread, 6),
            })
        # documented auto-rule: revisions are explained, not disputes
        if category is ConflictCategory.REVISION:
            resolver = ConflictResolver(
                self._store, emit=self._emit, clock=self._clock)
            conflict = resolver.apply_documented_rule(
                conflict.conflict_id, "revision-supersedes-v1")
        return conflict

    def detect_claims(
        self, claim_a: Any, claim_b: Any
    ) -> ConflictRecord | None:
        """Two claims about the same subject/predicate with different
        values (periods and currencies must match) conflict."""
        if claim_a.claim_id == claim_b.claim_id:
            return None
        if claim_a.subject != claim_b.subject:
            return None
        if claim_a.predicate != claim_b.predicate:
            return None
        if claim_a.period_start != claim_b.period_start \
                or claim_a.period_end != claim_b.period_end:
            return None  # different periods explain the difference
        if claim_a.currency and claim_b.currency \
                and claim_a.currency != claim_b.currency:
            return None
        if claim_a.value is None or claim_b.value is None:
            if claim_a.value == claim_b.value:
                return None
            # one side has a value, other doesn't → not a value conflict
            return None
        if claim_a.value == claim_b.value:
            return None
        pair_key = content_hash({
            "claims": sorted([claim_a.claim_id, claim_b.claim_id]),
        })
        conflict_id = f"conf-{pair_key[:32]}"
        existing = self._store.get_conflict(conflict_id)
        if existing is not None:
            return existing
        now = self._clock()
        conflict = ConflictRecord(
            conflict_id=conflict_id,
            category=ConflictCategory.CLAIM_CONFLICT,
            severity=ConflictSeverity.MEDIUM,
            state=ConflictState.OPEN,
            subject=claim_a.subject,
            detected_at=now,
            metric=claim_a.predicate,
            period=str(claim_a.period_start or ""),
            comparability={
                "state": "comparable",
                "factors": {
                    "category": [claim_a.category.value,
                                 claim_b.category.value],
                    "currency": [claim_a.currency, claim_b.currency],
                },
                "reasons": [],
            },
            competing_evidence=(),
            competing_claims=(claim_a.claim_id, claim_b.claim_id),
            updated_at=now,
        )
        written = self._store.put_conflict(conflict)
        if written and self._emit:
            self._emit("conflict.detected", {
                "conflict_id": conflict.conflict_id,
                "category": conflict.category.value,
                "severity": conflict.severity.value,
                "subject": conflict.subject,
                "competing_claims": list(conflict.competing_claims),
            })
        return conflict

    def conflict_for_claim_evidence(
        self, claim: Any, ev: EvidenceRecord, value: Decimal | None
    ) -> ConflictRecord | None:
        """Open (or fetch) a conflict between a claim and one piece of
        contradicting evidence.  Comparability (currency/units/period)
        has already been checked by the verifier before calling."""
        pair_key = content_hash({
            "claim": claim.claim_id, "ev": ev.evidence_id})
        conflict_id = f"conf-{pair_key[:32]}"
        existing = self._store.get_conflict(conflict_id)
        if existing is not None:
            return existing
        now = self._clock()
        conflict = ConflictRecord(
            conflict_id=conflict_id,
            category=ConflictCategory.VALUE_MISMATCH,
            severity=self._severity(
                relative_diff(claim.value_decimal, value)
                if (claim.value_decimal is not None and value is not None)
                else 0.0),
            state=ConflictState.OPEN,
            subject=claim.subject,
            detected_at=now,
            metric=claim.predicate,
            period=str(claim.period_start or claim.period_end or ""),
            comparability={
                "state": "comparable",
                "factors": {
                    "currency": [claim.currency, ev.currency],
                    "units": [claim.units, ev.units],
                    "claim_value": claim.value,
                    "evidence_value": str(value) if value else None,
                },
                "reasons": [],
            },
            competing_evidence=(_entry(ev, value),),
            competing_claims=(claim.claim_id,),
            updated_at=now,
        )
        written = self._store.put_conflict(conflict)
        if written and self._emit:
            self._emit("conflict.detected", {
                "conflict_id": conflict.conflict_id,
                "category": conflict.category.value,
                "severity": conflict.severity.value,
                "subject": conflict.subject,
                "competing_claims": [claim.claim_id],
                "competing_evidence": [ev.evidence_id],
            })
        return conflict

    def conflicts_for_subject(
        self, subject: str, *, states: tuple[ConflictState, ...] = (
            ConflictState.OPEN, ConflictState.UNDER_REVIEW)
    ) -> list[ConflictRecord]:
        out: list[ConflictRecord] = []
        for state in states:
            out.extend(self._store.list_conflicts(
                subject=subject, state=state.value))
        return out

    def get(self, conflict_id: str) -> ConflictRecord:
        record = self._store.get_conflict(conflict_id)
        if record is None:
            raise ConflictNotFoundError(
                f"unknown conflict {conflict_id!r}",
                context={"conflict_id": conflict_id})
        return record


class ConflictResolver:
    """Explicit conflict lifecycle — explanations, never deletions."""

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

    def get(self, conflict_id: str) -> ConflictRecord:
        record = self._store.get_conflict(conflict_id)
        if record is None:
            raise ConflictNotFoundError(
                f"unknown conflict {conflict_id!r}",
                context={"conflict_id": conflict_id})
        return record

    def transition(
        self,
        conflict_id: str,
        new_state: ConflictState | str,
        *,
        explanation: str = "",
        evidence_ids: tuple[str, ...] | list[str] = (),
        rule: str = "",
        actor: str = "system",
    ) -> ConflictRecord:
        """Move a conflict through its lifecycle (append-only history)."""
        record = self.get(conflict_id)
        state = (new_state if isinstance(new_state, ConflictState)
                 else ConflictState(str(new_state)))
        if state not in CONFLICT_TRANSITIONS[record.state]:
            raise ConflictStateError(
                f"conflict cannot move {record.state.value} → "
                f"{state.value}",
                context={"conflict_id": conflict_id,
                         "from": record.state.value,
                         "to": state.value,
                         "allowed": sorted(
                             s.value for s in
                             CONFLICT_TRANSITIONS[record.state])})
        needs_explanation = state in (
            ConflictState.EXPLAINED, ConflictState.RESOLVED,
            ConflictState.UNRESOLVED)
        if needs_explanation and not explanation.strip():
            raise ConflictStateError(
                f"{state.value} requires a non-empty explanation",
                context={"conflict_id": conflict_id,
                         "state": state.value})
        if rule and rule not in DOCUMENTED_RULES:
            raise ConflictStateError(
                f"unknown resolution rule {rule!r}",
                context={"conflict_id": conflict_id, "rule": rule})
        if state is ConflictState.RESOLVED and not evidence_ids:
            raise ConflictStateError(
                "resolution requires resolution evidence ids",
                context={"conflict_id": conflict_id,
                         "state": state.value})
        now = self._clock()
        entry = {
            "from": record.state.value,
            "to": state.value,
            "at": iso(now),
            "explanation": explanation[:2000],
            "evidence_ids": list(evidence_ids),
            "rule": rule,
            "actor": actor,
        }
        resolution: dict[str, Any] | None = dict(record.resolution) \
            if record.resolution else None
        if state in (ConflictState.EXPLAINED, ConflictState.RESOLVED,
                     ConflictState.UNRESOLVED):
            resolution = {
                "state": state.value,
                "explanation": explanation[:2000],
                "evidence_ids": list(evidence_ids),
                "rule": rule,
                "resolved_at": iso(now),
                "actor": actor,
            }
        updated = ConflictRecord(
            conflict_id=record.conflict_id,
            category=record.category,
            severity=record.severity,
            state=state,
            subject=record.subject,
            detected_at=record.detected_at,
            comparability=record.comparability,
            metric=record.metric,
            period=record.period,
            competing_evidence=record.competing_evidence,
            competing_claims=record.competing_claims,
            resolution=resolution,
            history=(*record.history, entry),
            updated_at=now,
        )
        self._store.put_conflict(updated)
        if self._emit:
            topic = {
                ConflictState.RESOLVED: "conflict.resolved",
                ConflictState.EXPLAINED: "conflict.explained",
            }.get(state, "conflict.updated")
            self._emit(topic, {
                "conflict_id": conflict_id,
                "state": state.value,
                "rule": rule or None,
                "explanation": explanation[:300],
            })
        return updated

    def apply_documented_rule(
        self, conflict_id: str, rule: str, *, explanation: str = ""
    ) -> ConflictRecord:
        """Apply one of :data:`DOCUMENTED_RULES` (auto-explain)."""
        if rule not in DOCUMENTED_RULES:
            raise ConflictStateError(
                f"unknown documented rule {rule!r}",
                context={"conflict_id": conflict_id, "rule": rule,
                         "available": sorted(DOCUMENTED_RULES)})
        record = self.get(conflict_id)
        text = explanation or DOCUMENTED_RULES[rule]
        if record.state in (ConflictState.EXPLAINED,
                            ConflictState.RESOLVED,
                            ConflictState.UNRESOLVED):
            return record
        return self.transition(
            record.conflict_id, ConflictState.EXPLAINED,
            explanation=text, rule=rule, actor="documented-rule")

    def resolve(
        self, conflict_id: str, *, explanation: str,
        evidence_ids: tuple[str, ...] | list[str] = (),
        actor: str = "system",
    ) -> ConflictRecord:
        """Resolve with mandatory explanation + supporting evidence."""
        if not evidence_ids:
            raise ConflictStateError(
                "resolution requires resolution evidence ids",
                context={"conflict_id": conflict_id})
        return self.transition(
            conflict_id, ConflictState.RESOLVED,
            explanation=explanation, evidence_ids=evidence_ids,
            actor=actor)

    def open_conflicts(self, *, subject: str | None = None,
                       limit: int = 500) -> list[ConflictRecord]:
        filters_states = (ConflictState.OPEN, ConflictState.UNDER_REVIEW)
        out: list[ConflictRecord] = []
        for st in filters_states:
            out.extend(self._store.list_conflicts(
                state=st.value, subject=subject, limit=limit))
        return out
