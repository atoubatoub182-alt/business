"""EvidenceRegistry — record, revise, invalidate, integrity-check.

Evidence writes are idempotent (identical content is not duplicated),
revisions never destroy history, and every state change emits an event
*after* persistence.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Mapping

from omar_data.versioning import content_hash

from .errors import (
    EvidenceIntegrityError,
    EvidenceNotFoundError,
    EvidenceValidationError,
)
from .models import (
    EvidenceRecord,
    iso,
    now_utc,
    parse_timestamp,
)
from .policy import EvidencePolicy, EvidencePolicyRegistry
from .security import guard_payload, validate_source_ref
from .store import EvidenceStore
from .types import ContentClass, EvidenceType, IntegrityStatus

__all__ = ["EvidenceRegistry"]

_Emit = Callable[[str, Mapping[str, Any]], None] | None


class EvidenceRegistry:
    """Create and maintain :class:`EvidenceRecord` rows."""

    def __init__(
        self,
        store: EvidenceStore,
        *,
        policies: EvidencePolicyRegistry | None = None,
        emit: _Emit = None,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._store = store
        self._policies = policies or EvidencePolicyRegistry()
        self._emit = emit
        self._clock = clock

    @property
    def policy(self) -> EvidencePolicy:
        return self._policies.evidence()

    # -- creation ----------------------------------------------------------
    def record(
        self,
        *,
        evidence_id: str | None = None,
        evidence_type: EvidenceType | str,
        source_id: str,
        payload: Mapping[str, Any],
        acquired_at: datetime | str | None = None,
        published_at: datetime | str | None = None,
        fingerprint: str | None = None,
        subject: str = "",
        metric: str = "",
        value: Any = None,
        period: str | None = None,
        **meta: Any,
    ) -> tuple[EvidenceRecord, bool]:
        """Persist one evidence record.

        Returns ``(record, written)`` — ``written=False`` means an
        identical record already existed (idempotent re-write).

        Hash policy: ``normalized_hash`` is always recomputed from the
        payload (never trusted from input); ``raw_hash`` passes through
        only if it is a valid sha256 hex.
        """
        if not isinstance(payload, Mapping):
            raise EvidenceValidationError(
                "payload must be a mapping",
                context={"source_id": source_id})
        policy = self.policy
        guard_payload(payload, max_bytes=policy.max_payload_bytes)

        if isinstance(evidence_type, EvidenceType):
            etype = evidence_type
        else:
            try:
                etype = EvidenceType(str(evidence_type))
            except ValueError as exc:
                raise EvidenceValidationError(
                    f"unknown evidence_type {evidence_type!r}",
                    context={"source_id": source_id}) from exc
        acquired = (parse_timestamp(acquired_at, field_name="acquired_at")
                    if acquired_at is not None else self._clock())
        published = (parse_timestamp(published_at, field_name="published_at")
                     if published_at is not None else None)

        if fingerprint:
            fp = fingerprint
        elif subject or metric or value is not None:
            fp = _auto_fingerprint(etype, subject, metric, value, period)
        else:
            # no semantic fields — fall back to payload identity so
            # distinct observations never share a fingerprint
            fp = content_hash(dict(payload))
        eid = evidence_id or content_hash({
            "type": etype.value, "source": source_id, "fp": fp,
            "acquired": iso(acquired), "payload": dict(payload),
        })

        source_ref = validate_source_ref(meta.get("source_ref"))
        normalized_hash = content_hash(dict(payload))

        record = EvidenceRecord(
            evidence_id=eid,
            evidence_type=etype,
            source_id=source_id,
            acquired_at=acquired,
            fingerprint=fp,
            payload=dict(payload),
            source_ref=source_ref,
            provider_id=meta.get("provider_id"),
            acquisition_ref=meta.get("acquisition_ref"),
            instrument_id=meta.get("instrument_id"),
            raw_hash=meta.get("raw_hash"),
            normalized_hash=normalized_hash,
            published_at=published,
            valid_from=_opt_time(meta.get("valid_from"), "valid_from"),
            valid_until=_opt_time(meta.get("valid_until"), "valid_until"),
            reporting_period=meta.get("reporting_period"),
            currency=meta.get("currency"),
            units=meta.get("units"),
            language=meta.get("language"),
            content_class=ContentClass(
                meta.get("content_class") or ContentClass.PUBLIC.value),
            integrity_status=IntegrityStatus.VALID,
            parent_ids=tuple(meta.get("parent_ids") or ()),
            related_claim_ids=tuple(meta.get("related_claim_ids") or ()),
            version=int(meta.get("version") or 1),
            copyright=meta.get("copyright"),
            retention_until=_opt_time(meta.get("retention_until"),
                                      "retention_until"),
            recorded_at=self._clock(),
        )
        written = self._store.put_evidence(record)
        if written and self._emit:
            self._emit("evidence.recorded", {
                "evidence_id": record.evidence_id,
                "evidence_type": record.evidence_type.value,
                "source_id": record.source_id,
                "origin": record.origin,
                "fingerprint": record.fingerprint,
                "version": record.version,
            })
        return record, written

    def revise(
        self,
        evidence_id: str,
        *,
        payload: Mapping[str, Any] | None = None,
        change_summary: str = "",
        **meta: Any,
    ) -> EvidenceRecord:
        """New content version of existing evidence (history kept)."""
        current = self.get(evidence_id)
        from dataclasses import replace as dc_replace

        # history lives in the revisions table (append-only); the
        # record's parent_ids keep pointing at *other* evidence only
        changes: dict[str, Any] = {"version": current.version + 1}
        if payload is not None:
            policy = self.policy
            guard_payload(payload, max_bytes=policy.max_payload_bytes)
            changes["payload"] = dict(payload)
            changes["normalized_hash"] = content_hash(dict(payload))
        if meta.get("published_at") is not None:
            changes["published_at"] = parse_timestamp(
                meta["published_at"], field_name="published_at")
        if meta.get("valid_until") is not None:
            changes["valid_until"] = parse_timestamp(
                meta["valid_until"], field_name="valid_until")
        changes["integrity_status"] = IntegrityStatus.VALID
        changes["recorded_at"] = self._clock()
        updated = dc_replace(current, **changes)
        self._store.put_evidence(updated)
        if self._emit:
            self._emit("evidence.revised", {
                "evidence_id": evidence_id,
                "version": updated.version,
                "parent_version": current.version,
                "change_summary": change_summary or "revised",
            })
        return updated

    def invalidate(self, evidence_id: str, *, reason: str) -> EvidenceRecord:
        """Mark evidence invalid — the row itself is preserved."""
        record = self._store.set_evidence_status(
            evidence_id,
            integrity=IntegrityStatus.MISMATCH.value,
            reason=reason or "invalidated",
        )
        if record is None:
            raise EvidenceNotFoundError(
                f"unknown evidence {evidence_id!r}",
                context={"evidence_id": evidence_id})
        if self._emit:
            self._emit("evidence.invalidated", {
                "evidence_id": evidence_id,
                "reason": reason[:300],
            })
        return record

    def verify_integrity(self, evidence_id: str) -> dict[str, Any]:
        """Recompute payload hash; record VALID/MISMATCH honestly."""
        record = self.get(evidence_id)
        recomputed = record.content_digest
        stored = record.normalized_hash
        if stored is None:
            status = IntegrityStatus.MISMATCH if (
                record.integrity_status is IntegrityStatus.MISMATCH
            ) else IntegrityStatus.MISSING_HASH
        elif stored != recomputed:
            status = IntegrityStatus.MISMATCH
        elif record.integrity_status is IntegrityStatus.MISMATCH:
            # hashes match but the record was deliberately invalidated
            # (e.g. retracted) — the flag sticks until revised
            status = IntegrityStatus.MISMATCH
        else:
            status = IntegrityStatus.VALID
        if status != record.integrity_status:
            self._store.set_evidence_status(
                evidence_id, integrity=status.value,
                reason="integrity recheck")
        ok = status is IntegrityStatus.VALID
        return {
            "evidence_id": evidence_id,
            "status": status.value,
            "ok": ok,
            "stored_hash": stored,
            "recomputed_hash": recomputed,
        }

    def attach_claim(self, evidence_id: str, claim_id: str) -> EvidenceRecord:
        """Link evidence → claim (append-only on related_claim_ids)."""
        from dataclasses import replace as dc_replace

        record = self.get(evidence_id)
        if claim_id in record.related_claim_ids:
            return record
        self._store.add_evidence_claim_link(evidence_id, claim_id)
        if self._emit:
            self._emit("evidence.updated", {
                "evidence_id": evidence_id,
                "claim_id": claim_id,
                "change": "claim link added",
            })
        return self.get(evidence_id)

    # -- reads -------------------------------------------------------------
    def get(self, evidence_id: str) -> EvidenceRecord:
        record = self._store.get_evidence(evidence_id)
        if record is None:
            raise EvidenceNotFoundError(
                f"unknown evidence {evidence_id!r}",
                context={"evidence_id": evidence_id})
        return record

    def try_get(self, evidence_id: str) -> EvidenceRecord | None:
        return self._store.get_evidence(evidence_id)

    def list(
        self, *, evidence_type: str | None = None,
        source_id: str | None = None,
        instrument_id: str | None = None,
        limit: int = 500, offset: int = 0,
    ) -> list[EvidenceRecord]:
        return self._store.query_evidence(
            evidence_type=evidence_type, source_id=source_id,
            instrument_id=instrument_id, limit=limit, offset=offset)

    def revisions(self, evidence_id: str) -> list[dict[str, Any]]:
        return self._store.revisions("evidence", evidence_id)

    def count(self) -> int:
        return len(self._store.query_evidence(limit=500))


def _auto_fingerprint(
    etype: EvidenceType, subject: str, metric: str, value: Any,
    period: str | None,
) -> str:
    from .models import fingerprint_for

    return fingerprint_for(etype, subject or "", metric or "", value,
                           period)


def _opt_time(value: Any, field_name: str) -> datetime | None:
    if value is None:
        return None
    return parse_timestamp(value, field_name=field_name)
