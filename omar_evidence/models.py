"""Typed domain models for the Evidence & Truth Infrastructure.

Frozen dataclasses with strict validation: timezone-aware timestamps,
sha256 hex hashes, JSON-safe serialization.  Missing financial values
are never coerced to zero — they stay ``None``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from omar_data.versioning import content_hash, utcnow_iso

from .errors import (
    ClaimValidationError,
    EvidenceValidationError,
)
from .types import (
    ClaimCategory,
    ConflictCategory,
    ConflictSeverity,
    ConflictState,
    ContentClass,
    DerivationMethod,
    EvidenceType,
    IntegrityStatus,
    RelationshipType,
    VerificationStatus,
)

__all__ = [
    "parse_timestamp",
    "iso",
    "now_utc",
    "require_hash",
    "fingerprint_for",
    "EvidenceRecord",
    "ClaimRecord",
    "SourceProfile",
    "ConflictRecord",
    "VerificationAssessment",
    "EvidenceEdge",
]

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_MAX_ID = 256
_MAX_TEXT = 4096


# ---------------------------------------------------------------------------
# time / hash helpers
# ---------------------------------------------------------------------------

def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def parse_timestamp(value: Any, *, field_name: str) -> datetime:
    """Accept aware datetime or ISO-8601 string; reject naive values.

    Naive timestamps are never silently assumed to be UTC — that would
    corrupt temporal reasoning.
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise EvidenceValidationError(
                f"{field_name}: invalid ISO-8601 timestamp {value!r}",
                context={"field": field_name, "value": value[:64]},
            ) from exc
    else:
        raise EvidenceValidationError(
            f"{field_name}: expected datetime or ISO string, "
            f"got {type(value).__name__}",
            context={"field": field_name},
        )
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise EvidenceValidationError(
            f"{field_name}: timezone-aware timestamp required "
            "(naive times are never assumed to be UTC)",
            context={"field": field_name, "value": str(dt)},
        )
    return dt.astimezone(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat()


def require_hash(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _HEX64.match(value):
        raise EvidenceValidationError(
            f"{field_name}: expected 64-char lowercase sha256 hex",
            context={"field": field_name, "value": str(value)[:80]},
        )
    return value


def fingerprint_for(
    evidence_type: EvidenceType | str,
    subject: str,
    metric: str,
    value: Any,
    period: str | None,
) -> str:
    """Content fingerprint: identity of the *observation*, not bytes.

    Two providers reporting the same observation get the same
    fingerprint (useful for duplicate detection); different values for
    the same slot get different fingerprints (conflict candidates).
    """
    payload = {
        "t": str(evidence_type.value if isinstance(evidence_type, EvidenceType)
                 else evidence_type),
        "s": subject,
        "m": metric,
        "v": str(value) if value is not None else None,
        "p": period,
    }
    return content_hash(payload)


def _check_str(value: Any, name: str, *, required: bool = False,
               max_len: int = _MAX_TEXT) -> str | None:
    if value is None:
        if required:
            raise EvidenceValidationError(
                f"{name} is required", context={"field": name})
        return None
    if not isinstance(value, str):
        raise EvidenceValidationError(
            f"{name} must be a string", context={"field": name})
    if required and not value.strip():
        raise EvidenceValidationError(
            f"{name} must be non-empty", context={"field": name})
    if len(value) > max_len:
        raise EvidenceValidationError(
            f"{name} longer than {max_len} chars",
            context={"field": name, "length": len(value)})
    return value


def _check_id(value: Any, name: str, *, required: bool = True) -> str | None:
    out = _check_str(value, name, required=required, max_len=_MAX_ID)
    if out is not None and not out.strip():
        raise EvidenceValidationError(
            f"{name} must be non-empty", context={"field": name})
    return out


def _check_ids(seq: Any, name: str) -> tuple[str, ...]:
    if seq is None:
        return ()
    if isinstance(seq, (str, bytes)) or not isinstance(seq, Sequence):
        raise EvidenceValidationError(
            f"{name} must be a sequence of ids", context={"field": name})
    out: list[str] = []
    for item in seq:
        sid = _check_id(item, f"{name}[]")
        assert sid is not None
        out.append(sid)
    if len(out) > 512:
        raise EvidenceValidationError(
            f"{name} longer than 512 entries", context={"field": name})
    return tuple(out)


def _check_currency(value: Any, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.match(r"^[A-Za-z]{3}$", value):
        raise EvidenceValidationError(
            f"{name}: expected 3-letter currency code",
            context={"field": name, "value": str(value)[:16]})
    return value.upper()  # canonical uppercase storage


def _json_dict(value: Any, name: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise EvidenceValidationError(
            f"{name} must be a mapping", context={"field": name})
    return dict(value)


# ---------------------------------------------------------------------------
# EvidenceRecord
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EvidenceRecord:
    """One immutable-ish observation with full provenance metadata.

    ``version`` + ``parent_ids`` support revision chains; the payload
    is the normalized content used for value comparison.
    """

    evidence_id: str
    evidence_type: EvidenceType
    source_id: str
    acquired_at: datetime
    fingerprint: str
    payload: Mapping[str, Any] = field(default_factory=dict)

    source_ref: str | None = None
    provider_id: str | None = None
    acquisition_ref: str | None = None
    instrument_id: str | None = None
    raw_hash: str | None = None
    normalized_hash: str | None = None

    published_at: datetime | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None

    reporting_period: str | None = None
    currency: str | None = None
    units: str | None = None
    language: str | None = None

    content_class: ContentClass = ContentClass.PUBLIC
    integrity_status: IntegrityStatus = IntegrityStatus.UNKNOWN
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED

    parent_ids: tuple[str, ...] = ()
    related_claim_ids: tuple[str, ...] = ()
    version: int = 1
    copyright: str | None = None
    retention_until: datetime | None = None
    recorded_at: datetime | None = None

    def __post_init__(self) -> None:
        _check_id(self.evidence_id, "evidence_id")
        if not isinstance(self.evidence_type, EvidenceType):
            try:
                object.__setattr__(
                    self, "evidence_type", EvidenceType(self.evidence_type))
            except ValueError as exc:
                raise EvidenceValidationError(
                    f"unknown evidence_type {self.evidence_type!r}",
                    context={"evidence_id": self.evidence_id}) from exc
        _check_id(self.source_id, "source_id")
        if not isinstance(self.acquired_at, datetime):
            object.__setattr__(
                self, "acquired_at",
                parse_timestamp(self.acquired_at, field_name="acquired_at"))
        else:
            object.__setattr__(
                self, "acquired_at",
                parse_timestamp(self.acquired_at, field_name="acquired_at"))
        for fname in ("published_at", "valid_from", "valid_until",
                      "retention_until", "recorded_at"):
            raw = getattr(self, fname)
            if raw is not None:
                object.__setattr__(
                    self, fname,
                    parse_timestamp(raw, field_name=fname))
        if (self.valid_from is not None and self.valid_until is not None
                and self.valid_until <= self.valid_from):
            raise EvidenceValidationError(
                "valid_until must be after valid_from",
                context={"evidence_id": self.evidence_id})
        _check_str(self.source_ref, "source_ref", max_len=1024)
        _check_str(self.provider_id, "provider_id", max_len=128)
        _check_str(self.acquisition_ref, "acquisition_ref", max_len=256)
        _check_str(self.instrument_id, "instrument_id", max_len=256)
        require_hash(self.raw_hash, field_name="raw_hash")
        require_hash(self.normalized_hash, field_name="normalized_hash")
        if not _HEX64.match(str(self.fingerprint)):
            raise EvidenceValidationError(
                "fingerprint must be 64-char sha256 hex",
                context={"evidence_id": self.evidence_id,
                         "fingerprint": str(self.fingerprint)[:80]})
        _check_str(self.reporting_period, "reporting_period", max_len=64)
        object.__setattr__(self, "currency",
                           _check_currency(self.currency, "currency"))
        _check_str(self.units, "units", max_len=64)
        _check_str(self.language, "language", max_len=32)
        _check_str(self.copyright, "copyright", max_len=512)
        if not isinstance(self.version, int) or self.version < 1:
            raise EvidenceValidationError(
                "version must be an integer >= 1",
                context={"evidence_id": self.evidence_id})
        object.__setattr__(self, "parent_ids",
                           _check_ids(self.parent_ids, "parent_ids"))
        object.__setattr__(
            self, "related_claim_ids",
            _check_ids(self.related_claim_ids, "related_claim_ids"))
        if not isinstance(self.payload, Mapping):
            raise EvidenceValidationError(
                "payload must be a mapping",
                context={"evidence_id": self.evidence_id})
        # enum coercion for the remaining enums
        if not isinstance(self.content_class, ContentClass):
            object.__setattr__(self, "content_class",
                               ContentClass(self.content_class))
        if not isinstance(self.integrity_status, IntegrityStatus):
            object.__setattr__(self, "integrity_status",
                               IntegrityStatus(self.integrity_status))
        if not isinstance(self.verification_status, VerificationStatus):
            object.__setattr__(self, "verification_status",
                               VerificationStatus(self.verification_status))

    # -- properties --------------------------------------------------------
    @property
    def origin(self) -> str:
        return self.evidence_type.origin

    @property
    def is_model_evidence(self) -> bool:
        return self.origin == "model"

    @property
    def content_digest(self) -> str:
        """Hash of the normalized payload (recomputed on demand)."""
        return content_hash(dict(self.payload))

    def integrity_ok(self) -> bool:
        """True when recorded normalized_hash matches the payload."""
        if self.normalized_hash is None:
            return False
        return self.normalized_hash == self.content_digest

    def is_valid_at(self, when: datetime) -> bool:
        when = parse_timestamp(when, field_name="when")
        if self.valid_from is not None and when < self.valid_from:
            return False
        if self.valid_until is not None and when > self.valid_until:
            return False
        return True

    def as_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "evidence_type": self.evidence_type.value,
            "origin": self.origin,
            "source_id": self.source_id,
            "source_ref": self.source_ref,
            "provider_id": self.provider_id,
            "acquisition_ref": self.acquisition_ref,
            "instrument_id": self.instrument_id,
            "raw_hash": self.raw_hash,
            "normalized_hash": self.normalized_hash,
            "fingerprint": self.fingerprint,
            "published_at": iso(self.published_at),
            "acquired_at": iso(self.acquired_at),
            "valid_from": iso(self.valid_from),
            "valid_until": iso(self.valid_until),
            "reporting_period": self.reporting_period,
            "currency": self.currency,
            "units": self.units,
            "language": self.language,
            "content_class": self.content_class.value,
            "integrity_status": self.integrity_status.value,
            "verification_status": self.verification_status.value,
            "parent_ids": list(self.parent_ids),
            "related_claim_ids": list(self.related_claim_ids),
            "version": self.version,
            "copyright": self.copyright,
            "retention_until": iso(self.retention_until),
            "recorded_at": iso(self.recorded_at),
            "payload": dict(self.payload),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EvidenceRecord":
        return cls(
            evidence_id=data["evidence_id"],
            evidence_type=EvidenceType(data["evidence_type"]),
            source_id=data["source_id"],
            acquired_at=data["acquired_at"],
            fingerprint=data["fingerprint"],
            payload=dict(data.get("payload") or {}),
            source_ref=data.get("source_ref"),
            provider_id=data.get("provider_id"),
            acquisition_ref=data.get("acquisition_ref"),
            instrument_id=data.get("instrument_id"),
            raw_hash=data.get("raw_hash"),
            normalized_hash=data.get("normalized_hash"),
            published_at=data.get("published_at"),
            valid_from=data.get("valid_from"),
            valid_until=data.get("valid_until"),
            reporting_period=data.get("reporting_period"),
            currency=data.get("currency"),
            units=data.get("units"),
            language=data.get("language"),
            content_class=ContentClass(
                data.get("content_class") or ContentClass.PUBLIC.value),
            integrity_status=IntegrityStatus(
                data.get("integrity_status") or IntegrityStatus.UNKNOWN.value),
            verification_status=VerificationStatus(
                data.get("verification_status")
                or VerificationStatus.UNVERIFIED.value),
            parent_ids=tuple(data.get("parent_ids") or ()),
            related_claim_ids=tuple(data.get("related_claim_ids") or ()),
            version=int(data.get("version") or 1),
            copyright=data.get("copyright"),
            retention_until=data.get("retention_until"),
            recorded_at=data.get("recorded_at"),
        )


# ---------------------------------------------------------------------------
# ClaimRecord
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ClaimRecord:
    """A structured assertion with evidence references and state.

    Structured fields (subject/predicate/value/period) are primary;
    ``text`` is the human rendering.  ``value`` stays a string to keep
    Decimal precision through JSON (``value_decimal`` parses it).
    """

    claim_id: str
    text: str
    category: ClaimCategory
    subject: str
    predicate: str
    created_at: datetime
    derivation_method: DerivationMethod = DerivationMethod.DETERMINISTIC

    value: str | None = None
    units: str | None = None
    currency: str | None = None
    period_start: datetime | None = None
    period_end: datetime | None = None

    evaluated_at: datetime | None = None
    supporting_ids: tuple[str, ...] = ()
    contradicting_ids: tuple[str, ...] = ()
    confidence: Mapping[str, Any] | None = None
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    dependencies: tuple[str, ...] = ()
    version: int = 1
    history: tuple[Mapping[str, Any], ...] = ()
    extraction: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        _check_id(self.claim_id, "claim_id")
        _check_str(self.text, "text", required=True)
        if not isinstance(self.category, ClaimCategory):
            try:
                object.__setattr__(self, "category",
                                   ClaimCategory(self.category))
            except ValueError as exc:
                raise ClaimValidationError(
                    f"unknown claim category {self.category!r}",
                    context={"claim_id": self.claim_id}) from exc
        _check_str(self.subject, "subject", required=True, max_len=256)
        _check_str(self.predicate, "predicate", required=True, max_len=256)
        if not isinstance(self.created_at, datetime):
            object.__setattr__(
                self, "created_at",
                parse_timestamp(self.created_at, field_name="created_at"))
        else:
            object.__setattr__(
                self, "created_at",
                parse_timestamp(self.created_at, field_name="created_at"))
        for fname in ("period_start", "period_end", "evaluated_at"):
            raw = getattr(self, fname)
            if raw is not None:
                object.__setattr__(
                    self, fname, parse_timestamp(raw, field_name=fname))
        if (self.period_start is not None and self.period_end is not None
                and self.period_end < self.period_start):
            raise ClaimValidationError(
                "period_end before period_start",
                context={"claim_id": self.claim_id})
        # value: string decimal or None — never float, never 0-default
        if self.value is not None:
            if not isinstance(self.value, str):
                raise ClaimValidationError(
                    "claim value must be a decimal string (or None)",
                    context={"claim_id": self.claim_id,
                             "value": repr(self.value)[:64]})
            try:
                Decimal(self.value)
            except (InvalidOperation, ValueError) as exc:
                raise ClaimValidationError(
                    f"claim value {self.value!r} is not a decimal",
                    context={"claim_id": self.claim_id}) from exc
        object.__setattr__(self, "currency",
                           _check_currency(self.currency, "currency"))
        _check_str(self.units, "units", max_len=64)
        if not isinstance(self.derivation_method, DerivationMethod):
            object.__setattr__(
                self, "derivation_method",
                DerivationMethod(self.derivation_method))
        if not isinstance(self.verification_status, VerificationStatus):
            object.__setattr__(
                self, "verification_status",
                VerificationStatus(self.verification_status))
        object.__setattr__(self, "supporting_ids",
                           _check_ids(self.supporting_ids, "supporting_ids"))
        object.__setattr__(
            self, "contradicting_ids",
            _check_ids(self.contradicting_ids, "contradicting_ids"))
        object.__setattr__(self, "dependencies",
                           _check_ids(self.dependencies, "dependencies"))
        if not isinstance(self.version, int) or self.version < 1:
            raise ClaimValidationError(
                "version must be >= 1", context={"claim_id": self.claim_id})
        if self.confidence is not None and not isinstance(self.confidence,
                                                           Mapping):
            raise ClaimValidationError(
                "confidence must be a mapping",
                context={"claim_id": self.claim_id})
        if self.extraction is not None and not isinstance(self.extraction,
                                                           Mapping):
            raise ClaimValidationError(
                "extraction must be a mapping",
                context={"claim_id": self.claim_id})
        object.__setattr__(
            self, "history",
            tuple(dict(h) for h in (self.history or ())))

    @property
    def value_decimal(self) -> Decimal | None:
        if self.value is None:
            return None
        return Decimal(self.value)

    @property
    def is_ai_extracted(self) -> bool:
        return self.derivation_method is DerivationMethod.AI_EXTRACTION

    def as_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "text": self.text,
            "category": self.category.value,
            "subject": self.subject,
            "predicate": self.predicate,
            "value": self.value,
            "units": self.units,
            "currency": self.currency,
            "period_start": iso(self.period_start),
            "period_end": iso(self.period_end),
            "created_at": iso(self.created_at),
            "evaluated_at": iso(self.evaluated_at),
            "supporting_ids": list(self.supporting_ids),
            "contradicting_ids": list(self.contradicting_ids),
            "confidence": dict(self.confidence) if self.confidence else None,
            "verification_status": self.verification_status.value,
            "dependencies": list(self.dependencies),
            "derivation_method": self.derivation_method.value,
            "version": self.version,
            "history": [dict(h) for h in self.history],
            "extraction": dict(self.extraction) if self.extraction else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ClaimRecord":
        return cls(
            claim_id=data["claim_id"],
            text=data["text"],
            category=ClaimCategory(data["category"]),
            subject=data["subject"],
            predicate=data["predicate"],
            created_at=data["created_at"],
            derivation_method=DerivationMethod(
                data.get("derivation_method")
                or DerivationMethod.DETERMINISTIC.value),
            value=data.get("value"),
            units=data.get("units"),
            currency=data.get("currency"),
            period_start=data.get("period_start"),
            period_end=data.get("period_end"),
            evaluated_at=data.get("evaluated_at"),
            supporting_ids=tuple(data.get("supporting_ids") or ()),
            contradicting_ids=tuple(data.get("contradicting_ids") or ()),
            confidence=data.get("confidence"),
            verification_status=VerificationStatus(
                data.get("verification_status")
                or VerificationStatus.UNVERIFIED.value),
            dependencies=tuple(data.get("dependencies") or ()),
            version=int(data.get("version") or 1),
            history=tuple(data.get("history") or ()),
            extraction=data.get("extraction"),
        )


# ---------------------------------------------------------------------------
# SourceProfile
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SourceProfile:
    """Identity + known behaviour of one evidence source.

    ``official``/``primary`` are ``None`` when unknown — unknown is
    never dressed up as a positive classification.
    """

    source_id: str
    source_type: str = "unknown"
    organization: str | None = None
    official: bool | None = None
    primary: bool | None = None
    owner: str | None = None
    upstream_source_ids: tuple[str, ...] = ()
    categories: tuple[str, ...] = ()
    publication_behavior: str | None = None
    limitations: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    metadata_version: int = 1
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        _check_id(self.source_id, "source_id")
        _check_str(self.source_type, "source_type", required=True, max_len=64)
        _check_str(self.organization, "organization", max_len=256)
        _check_str(self.owner, "owner", max_len=256)
        _check_str(self.publication_behavior, "publication_behavior",
                   max_len=512)
        for i, lim in enumerate(self.limitations or ()):
            _check_str(lim, f"limitations[{i}]", max_len=512)
        for i, note in enumerate(self.notes or ()):
            _check_str(note, f"notes[{i}]", max_len=512)
        if not isinstance(self.metadata_version, int) \
                or self.metadata_version < 1:
            raise EvidenceValidationError(
                "metadata_version must be >= 1",
                context={"source_id": self.source_id})
        object.__setattr__(
            self, "upstream_source_ids",
            _check_ids(self.upstream_source_ids, "upstream_source_ids"))
        object.__setattr__(
            self, "categories",
            tuple(str(c) for c in (self.categories or ())))
        object.__setattr__(
            self, "limitations", tuple(self.limitations or ()))
        object.__setattr__(self, "notes", tuple(self.notes or ()))
        for fname in ("created_at", "updated_at"):
            raw = getattr(self, fname)
            if raw is not None:
                object.__setattr__(
                    self, fname, parse_timestamp(raw, field_name=fname))

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "source_type": self.source_type,
            "organization": self.organization,
            "official": self.official,
            "primary": self.primary,
            "owner": self.owner,
            "upstream_source_ids": list(self.upstream_source_ids),
            "categories": list(self.categories),
            "publication_behavior": self.publication_behavior,
            "limitations": list(self.limitations),
            "notes": list(self.notes),
            "metadata_version": self.metadata_version,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SourceProfile":
        return cls(
            source_id=data["source_id"],
            source_type=data.get("source_type", "unknown"),
            organization=data.get("organization"),
            official=data.get("official"),
            primary=data.get("primary"),
            owner=data.get("owner"),
            upstream_source_ids=tuple(data.get("upstream_source_ids") or ()),
            categories=tuple(data.get("categories") or ()),
            publication_behavior=data.get("publication_behavior"),
            limitations=tuple(data.get("limitations") or ()),
            notes=tuple(data.get("notes") or ()),
            metadata_version=int(data.get("metadata_version") or 1),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
        )


# ---------------------------------------------------------------------------
# ConflictRecord
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ConflictRecord:
    """Preserved disagreement: competing values + comparability + state.

    Historical rows are never deleted; ``resolution`` explains state
    changes and ``history`` appends every transition.
    """

    conflict_id: str
    category: ConflictCategory
    severity: ConflictSeverity
    state: ConflictState
    subject: str
    detected_at: datetime
    comparability: Mapping[str, Any] = field(default_factory=dict)
    metric: str | None = None
    period: str | None = None
    competing_evidence: tuple[Mapping[str, Any], ...] = ()
    competing_claims: tuple[str, ...] = ()
    resolution: Mapping[str, Any] | None = None
    history: tuple[Mapping[str, Any], ...] = ()
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        _check_id(self.conflict_id, "conflict_id")
        if not isinstance(self.category, ConflictCategory):
            object.__setattr__(self, "category",
                               ConflictCategory(self.category))
        if not isinstance(self.severity, ConflictSeverity):
            object.__setattr__(self, "severity",
                               ConflictSeverity(self.severity))
        if not isinstance(self.state, ConflictState):
            object.__setattr__(self, "state", ConflictState(self.state))
        _check_str(self.subject, "subject", required=True, max_len=256)
        _check_str(self.metric, "metric", max_len=128)
        _check_str(self.period, "period", max_len=64)
        if not isinstance(self.detected_at, datetime):
            object.__setattr__(
                self, "detected_at",
                parse_timestamp(self.detected_at, field_name="detected_at"))
        else:
            object.__setattr__(
                self, "detected_at",
                parse_timestamp(self.detected_at, field_name="detected_at"))
        if self.updated_at is not None:
            object.__setattr__(
                self, "updated_at",
                parse_timestamp(self.updated_at, field_name="updated_at"))
        if not isinstance(self.comparability, Mapping):
            raise EvidenceValidationError(
                "comparability must be a mapping",
                context={"conflict_id": self.conflict_id})
        object.__setattr__(
            self, "competing_evidence",
            tuple(dict(e) for e in (self.competing_evidence or ())))
        object.__setattr__(
            self, "competing_claims",
            _check_ids(self.competing_claims, "competing_claims"))
        object.__setattr__(
            self, "history",
            tuple(dict(h) for h in (self.history or ())))

    @property
    def is_open(self) -> bool:
        return self.state in (ConflictState.OPEN, ConflictState.UNDER_REVIEW)

    def as_dict(self) -> dict[str, Any]:
        return {
            "conflict_id": self.conflict_id,
            "category": self.category.value,
            "severity": self.severity.value,
            "state": self.state.value,
            "subject": self.subject,
            "metric": self.metric,
            "period": self.period,
            "detected_at": iso(self.detected_at),
            "updated_at": iso(self.updated_at),
            "comparability": dict(self.comparability),
            "competing_evidence": [dict(e) for e in self.competing_evidence],
            "competing_claims": list(self.competing_claims),
            "resolution": dict(self.resolution) if self.resolution else None,
            "history": [dict(h) for h in self.history],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ConflictRecord":
        return cls(
            conflict_id=data["conflict_id"],
            category=ConflictCategory(data["category"]),
            severity=ConflictSeverity(data["severity"]),
            state=ConflictState(data["state"]),
            subject=data["subject"],
            detected_at=data["detected_at"],
            comparability=dict(data.get("comparability") or {}),
            metric=data.get("metric"),
            period=data.get("period"),
            competing_evidence=tuple(
                dict(e) for e in (data.get("competing_evidence") or ())),
            competing_claims=tuple(data.get("competing_claims") or ()),
            resolution=data.get("resolution"),
            history=tuple(
                dict(h) for h in (data.get("history") or ())),
            updated_at=data.get("updated_at"),
        )


# ---------------------------------------------------------------------------
# VerificationAssessment
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class VerificationAssessment:
    """Immutable record of one claim verification run.

    Everything needed to reproduce the conclusion: the policy version,
    the evidence considered/excluded (with reasons), applied rules,
    uncertainty and what additional evidence would help.
    """

    assessment_id: str
    claim_id: str
    status: VerificationStatus
    as_of: datetime
    assessed_at: datetime
    policy_version: str

    dimensions: Mapping[str, Any] = field(default_factory=dict)
    rules_applied: tuple[str, ...] = ()
    considered_ids: tuple[str, ...] = ()
    excluded: tuple[Mapping[str, Any], ...] = ()
    uncertainty: tuple[str, ...] = ()
    needed: tuple[str, ...] = ()
    independence: Mapping[str, Any] = field(default_factory=dict)
    conflicts: tuple[str, ...] = ()
    supporting_ids: tuple[str, ...] = ()
    contradicting_ids: tuple[str, ...] = ()
    report: Mapping[str, Any] = field(default_factory=dict)
    correlation_id: str | None = None

    def __post_init__(self) -> None:
        _check_id(self.assessment_id, "assessment_id")
        _check_id(self.claim_id, "claim_id")
        if not isinstance(self.status, VerificationStatus):
            object.__setattr__(self, "status",
                               VerificationStatus(self.status))
        for fname in ("as_of", "assessed_at"):
            object.__setattr__(
                self, fname,
                parse_timestamp(getattr(self, fname), field_name=fname))
        _check_str(self.policy_version, "policy_version", required=True,
                   max_len=64)
        if not isinstance(self.dimensions, Mapping):
            raise EvidenceValidationError("dimensions must be a mapping")
        object.__setattr__(self, "rules_applied",
                           tuple(str(r) for r in (self.rules_applied or ())))
        object.__setattr__(self, "considered_ids",
                           _check_ids(self.considered_ids, "considered_ids"))
        object.__setattr__(
            self, "excluded",
            tuple(dict(e) for e in (self.excluded or ())))
        object.__setattr__(self, "uncertainty",
                           tuple(str(u) for u in (self.uncertainty or ())))
        object.__setattr__(self, "needed",
                           tuple(str(n) for n in (self.needed or ())))
        object.__setattr__(self, "conflicts",
                           _check_ids(self.conflicts, "conflicts"))
        object.__setattr__(self, "supporting_ids",
                           _check_ids(self.supporting_ids, "supporting_ids"))
        object.__setattr__(
            self, "contradicting_ids",
            _check_ids(self.contradicting_ids, "contradicting_ids"))
        if not isinstance(self.independence, Mapping):
            raise EvidenceValidationError("independence must be a mapping")
        if not isinstance(self.report, Mapping):
            raise EvidenceValidationError("report must be a mapping")

    def as_dict(self) -> dict[str, Any]:
        return {
            "assessment_id": self.assessment_id,
            "claim_id": self.claim_id,
            "status": self.status.value,
            "as_of": iso(self.as_of),
            "assessed_at": iso(self.assessed_at),
            "policy_version": self.policy_version,
            "dimensions": dict(self.dimensions),
            "rules_applied": list(self.rules_applied),
            "considered_ids": list(self.considered_ids),
            "excluded": [dict(e) for e in self.excluded],
            "uncertainty": list(self.uncertainty),
            "needed": list(self.needed),
            "independence": dict(self.independence),
            "conflicts": list(self.conflicts),
            "supporting_ids": list(self.supporting_ids),
            "contradicting_ids": list(self.contradicting_ids),
            "report": dict(self.report),
            "correlation_id": self.correlation_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "VerificationAssessment":
        return cls(
            assessment_id=data["assessment_id"],
            claim_id=data["claim_id"],
            status=VerificationStatus(data["status"]),
            as_of=data["as_of"],
            assessed_at=data["assessed_at"],
            policy_version=data["policy_version"],
            dimensions=dict(data.get("dimensions") or {}),
            rules_applied=tuple(data.get("rules_applied") or ()),
            considered_ids=tuple(data.get("considered_ids") or ()),
            excluded=tuple(
                dict(e) for e in (data.get("excluded") or ())),
            uncertainty=tuple(data.get("uncertainty") or ()),
            needed=tuple(data.get("needed") or ()),
            independence=dict(data.get("independence") or {}),
            conflicts=tuple(data.get("conflicts") or ()),
            supporting_ids=tuple(data.get("supporting_ids") or ()),
            contradicting_ids=tuple(
                data.get("contradicting_ids") or ()),
            report=dict(data.get("report") or {}),
            correlation_id=data.get("correlation_id"),
        )


# ---------------------------------------------------------------------------
# EvidenceEdge
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EvidenceEdge:
    """One directed relationship in the evidence graph."""

    edge_id: str
    from_id: str
    to_id: str
    rel_type: RelationshipType
    metadata: Mapping[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _check_id(self.edge_id, "edge_id")
        _check_id(self.from_id, "from_id")
        _check_id(self.to_id, "to_id")
        if self.from_id == self.to_id:
            raise EvidenceValidationError(
                "self-edges are not allowed",
                context={"edge_id": self.edge_id, "node": self.from_id})
        if not isinstance(self.rel_type, RelationshipType):
            object.__setattr__(self, "rel_type",
                               RelationshipType(self.rel_type))
        if not isinstance(self.metadata, Mapping):
            raise EvidenceValidationError("edge metadata must be a mapping")
        if self.created_at is not None:
            object.__setattr__(
                self, "created_at",
                parse_timestamp(self.created_at, field_name="created_at"))

    def as_dict(self) -> dict[str, Any]:
        return {
            "edge_id": self.edge_id,
            "from_id": self.from_id,
            "to_id": self.to_id,
            "rel_type": self.rel_type.value,
            "metadata": dict(self.metadata),
            "created_at": iso(self.created_at),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EvidenceEdge":
        return cls(
            edge_id=data["edge_id"],
            from_id=data["from_id"],
            to_id=data["to_id"],
            rel_type=RelationshipType(data["rel_type"]),
            metadata=dict(data.get("metadata") or {}),
            created_at=data.get("created_at"),
        )
