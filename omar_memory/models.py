"""Canonical knowledge model for Phase 1.6.

Structured, versioned, evidence-linked records. Design rules:

* stable content-derived ids (``ent-``/``fact-``/``rel-``/``evt-``/
  ``ana-``/``obs-`` + 32-hex digest) — reproducible across runs;
* timezone-aware ISO-8601 timestamps only (naive rejected);
* Decimal-safe string values for financial quantities (missing
  stays ``None`` — never ``0``);
* integrity digest recomputed from structured fields (tamper check);
* JSON only for controlled extensible metadata, never for the
  searchable core fields.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field, replace as dc_replace
from datetime import datetime, timezone
from typing import Any, Mapping

from .types import (
    AdmissionPolicy,
    AnalysisType,
    ChangeKind,
    EntityType,
    EventCategory,
    FactDataType,
    IdentityState,
    KnowledgeStatus,
    ObservationKind,
    RelationshipType,
    ReviewState,
    normalize_verification_state,
)

__all__ = [
    "KnowledgeEntity",
    "EntityAlias",
    "ExternalIdentifier",
    "EntityMerge",
    "KnowledgeFact",
    "KnowledgeRelationship",
    "KnowledgeEvent",
    "KnowledgeAnalysis",
    "KnowledgeObservation",
    "KnowledgeRevision",
    "KnowledgeSnapshot",
    "KnowledgeCollection",
    "KnowledgeSourceRef",
    "KnowledgeEvidenceRef",
    "KnowledgeAssessment",
    "KnowledgeConflict",
    "KnowledgeDerivation",
    "KnowledgePolicy",
    "TaskContext",
    "utcnow_iso",
    "parse_ts",
    "content_hash",
    "normalize_name",
    "normalize_token",
    "normalize_identifier",
]

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"^[a-z]{2,8}-[0-9a-f]{32}$")
_SLUG_RE = re.compile(r"[^a-z0-9]+")


def utcnow_iso() -> str:
    """Current UTC instant, ISO-8601 with ``+00:00`` (lexicographically
    sortable — the persistence convention used since Phase 1.3)."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_ts(value: str | datetime | None, *, field_name: str = "ts"
             ) -> datetime | None:
    """Parse to an aware datetime; naive input is rejected."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value).strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError as exc:
            raise ValueError(
                f"{field_name}: invalid timestamp {value!r}") from exc
    if dt.tzinfo is None:
        raise ValueError(f"{field_name}: naive timestamps not allowed")
    return dt.astimezone(timezone.utc)


def iso(value: str | datetime | None, *, field_name: str = "ts"
        ) -> str | None:
    dt = parse_ts(value, field_name=field_name)
    if dt is None:
        return None
    return dt.isoformat(timespec="seconds")


def content_hash(payload: Mapping[str, Any]) -> str:
    """Deterministic sha256 over a canonical JSON projection."""
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      default=str, ensure_ascii=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _digest_id(prefix: str, payload: Mapping[str, Any]) -> str:
    return f"{prefix}-{content_hash(payload)[:32]}"


def normalize_name(name: str) -> str:
    """Canonical form for *candidate matching only* (stored canonical
    names are never rewritten).

    lowercase, unicode NFKD (diacritics folded), punctuation → space,
    legal suffixes dropped **for comparison**, whitespace collapsed.
    """
    text = unicodedata.normalize("NFKD", str(name))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = _SLUG_RE.sub(" ", text).strip()
    tokens = [t for t in text.split() if t not in _LEGAL_SUFFIXES]
    return " ".join(tokens) if tokens else text


_LEGAL_SUFFIXES = frozenset({
    "inc", "incorporated", "corp", "corporation", "co", "company",
    "ltd", "limited", "llc", "llp", "plc", "sa", "sas", "ag", "kgaa",
    "as", "nv", "bv", "spa", "srl", "gmbh", "mbh", "oy", "ab", "pb",
    "holdings", "holding", "group", "the", "incorporation",
    "incorp", "cooperative", "coop", "partnership",
})


def normalize_token(text: str) -> str:
    """Loose comparison token (see ``normalize_name``)."""
    return normalize_name(text)


def normalize_identifier(id_type: str, value: str) -> str:
    """Normalize an external identifier by kind (never invents)."""
    kind = str(id_type).strip().lower()
    raw = str(value).strip()
    if kind in ("ticker", "symbol"):
        return raw.upper()
    if kind == "cik":
        digits = re.sub(r"\D", "", raw)
        return digits.zfill(10) if digits else raw.upper()
    if kind in ("isin", "cusip", "figi", "lei"):
        return re.sub(r"[^A-Za-z0-9]", "", raw).upper()
    if kind in ("mic", "exchange"):
        return raw.upper()
    return raw


def _require_ts(value: str | None, name: str) -> str | None:
    return iso(value, field_name=name)


def _jsonable(value: Any) -> Any:
    """Validate JSON-safety (raises on non-serializable content)."""
    json.dumps(value, default=_json_fallback)


def _json_fallback(obj: Any) -> Any:
    raise TypeError(
        f"memory payload contains non-JSON type {type(obj).__name__}")


def _check_text(value: str, name: str, max_len: int) -> str:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{name} must not be empty")
    if len(text) > max_len:
        raise ValueError(f"{name} exceeds {max_len} chars")
    return text


def _check_refs(values: Any, name: str) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        values = (values,)
    out: list[str] = []
    for v in values:
        s = str(v).strip()
        if not s:
            continue
        if len(s) > 256:
            raise ValueError(f"{name} reference too long")
        out.append(s)
    return tuple(out)


# ---------------------------------------------------------------------------
# reference value objects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeSourceRef:
    """A reference to where information came from (provider/doc)."""

    source_id: str
    source_ref: str | None = None
    acquired_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"source_id": self.source_id,
                "source_ref": self.source_ref,
                "acquired_at": self.acquired_at}


@dataclass(frozen=True)
class KnowledgeEvidenceRef:
    """A link into ``omar_evidence`` (never invented)."""

    evidence_id: str
    claim_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"evidence_id": self.evidence_id,
                "claim_id": self.claim_id}


@dataclass(frozen=True)
class KnowledgeAssessment:
    """Confidence metadata attached to knowledge objects."""

    confidence: float | None = None
    method: str = "unknown"
    assessed_at: str | None = None
    notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.confidence is not None and not (
                0.0 <= float(self.confidence) <= 1.0):
            raise ValueError("confidence must be within [0, 1]")

    def as_dict(self) -> dict[str, Any]:
        return {"confidence": self.confidence, "method": self.method,
                "assessed_at": self.assessed_at,
                "notes": list(self.notes)}


@dataclass(frozen=True)
class KnowledgeConflict:
    """Pointer to an ``omar_evidence`` conflict (memory preserves,
    never resolves on its own)."""

    conflict_id: str
    state: str = "open"
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"conflict_id": self.conflict_id, "state": self.state,
                "note": self.note}


@dataclass(frozen=True)
class KnowledgeDerivation:
    """How a derived/analysis record was produced."""

    method: str                      # deterministic | ai_extraction | …
    methodology_version: str = "1.0"
    provider_id: str | None = None
    model_id: str | None = None
    assumptions: tuple[str, ...] = ()
    inputs: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {"method": self.method,
                "methodology_version": self.methodology_version,
                "provider_id": self.provider_id,
                "model_id": self.model_id,
                "assumptions": list(self.assumptions),
                "inputs": list(self.inputs)}


@dataclass(frozen=True)
class KnowledgePolicy:
    """Versioned memory policy (admission / retention / retrieval)."""

    kind: str                       # admission | retention | retrieval
    version: str
    definition: Mapping[str, Any]
    created_at: str = field(default_factory=utcnow_iso)
    active: bool = True

    def __post_init__(self) -> None:
        if not str(self.version).strip():
            raise ValueError("policy version required")
        _jsonable(dict(self.definition))

    @property
    def policy_id(self) -> str:
        return f"{self.kind}@{self.version}"

    def as_dict(self) -> dict[str, Any]:
        return {"policy_id": self.policy_id, "kind": self.kind,
                "version": self.version,
                "definition": dict(self.definition),
                "created_at": self.created_at, "active": self.active}


# ---------------------------------------------------------------------------
# entity memory
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EntityAlias:
    alias: str
    alias_type: str = "name"        # name | short | ticker | former
    source_ref: str | None = None
    created_at: str = field(default_factory=utcnow_iso)

    def as_dict(self) -> dict[str, Any]:
        return {"alias": self.alias, "alias_type": self.alias_type,
                "source_ref": self.source_ref,
                "created_at": self.created_at}


@dataclass(frozen=True)
class ExternalIdentifier:
    id_type: str                    # ticker | isin | cik | lei | …
    id_value: str                   # normalized
    exchange: str | None = None     # disambiguates ticker collisions
    verified: bool = False
    source_ref: str | None = None

    def __post_init__(self) -> None:
        # normalize stored values (idempotent) so lookups match
        object.__setattr__(self, "id_type",
                           str(self.id_type).strip().lower())
        object.__setattr__(
            self, "id_value",
            normalize_identifier(self.id_type, self.id_value))
        if self.exchange:
            object.__setattr__(self, "exchange",
                               str(self.exchange).strip().upper())

    def key(self) -> str:
        scope = f"{self.exchange or ''}:{self.id_value}".lower()
        return f"{self.id_type.lower()}:{scope}"

    def as_dict(self) -> dict[str, Any]:
        return {"id_type": self.id_type, "id_value": self.id_value,
                "exchange": self.exchange, "verified": self.verified,
                "source_ref": self.source_ref}


@dataclass(frozen=True)
class KnowledgeEntity:
    """Persistent canonical entity (company, instrument, country…)."""

    entity_id: str
    entity_type: EntityType
    canonical_name: str
    norm_name: str
    country: str | None = None
    jurisdiction: str | None = None
    identity_state: IdentityState = IdentityState.CANONICAL
    identity_confidence: float | None = None
    aliases: tuple[EntityAlias, ...] = ()
    identifiers: tuple[ExternalIdentifier, ...] = ()
    related_ids: tuple[str, ...] = ()
    source_refs: tuple[KnowledgeSourceRef, ...] = ()
    evidence_refs: tuple[KnowledgeEvidenceRef, ...] = ()
    created_at: str = field(default_factory=utcnow_iso)
    updated_at: str = field(default_factory=utcnow_iso)
    version: int = 1
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.entity_id:
            raise ValueError("entity_id required")
        _check_text(self.canonical_name, "canonical_name", 512)
        if self.identity_confidence is not None and not (
                0.0 <= self.identity_confidence <= 1.0):
            raise ValueError("identity_confidence must be in [0, 1]")
        _jsonable(dict(self.metadata))

    @classmethod
    def create(cls, entity_type: EntityType | str, canonical_name: str,
               *, entity_id: str | None = None,
               country: str | None = None,
               jurisdiction: str | None = None,
               aliases: tuple[EntityAlias, ...] = (),
               identifiers: tuple[ExternalIdentifier, ...] = (),
               source_refs: tuple[KnowledgeSourceRef, ...] = (),
               evidence_refs: tuple[KnowledgeEvidenceRef, ...] = (),
               metadata: Mapping[str, Any] | None = None,
               created_at: str | None = None) -> "KnowledgeEntity":
        etype = EntityType.coerce(entity_type)
        name = _check_text(canonical_name, "canonical_name", 512)
        norm = normalize_name(name)
        now = created_at or utcnow_iso()
        if entity_id is None:
            entity_id = _digest_id(
                "ent", {"type": etype.value, "norm": norm,
                        "country": (country or "").lower()})
        ts = iso(now, field_name="created_at") or utcnow_iso()
        return cls(
            entity_id=entity_id, entity_type=etype, canonical_name=name,
            norm_name=norm, country=country, jurisdiction=jurisdiction,
            aliases=tuple(aliases), identifiers=tuple(identifiers),
            source_refs=tuple(source_refs),
            evidence_refs=tuple(evidence_refs),
            created_at=ts, updated_at=ts,
            metadata=dict(metadata or {}),
        )

    @property
    def content_digest(self) -> str:
        return content_hash({
            "entity_id": self.entity_id,
            "type": self.entity_type.value,
            "name": self.canonical_name,
            "norm": self.norm_name,
            "country": self.country,
            "jurisdiction": self.jurisdiction,
            "aliases": [a.alias for a in self.aliases],
            "identifiers": [i.key() for i in self.identifiers],
            "related": sorted(self.related_ids),
            "version": self.version,
        })

    def as_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "entity_type": self.entity_type.value,
            "canonical_name": self.canonical_name,
            "norm_name": self.norm_name,
            "country": self.country,
            "jurisdiction": self.jurisdiction,
            "identity_state": self.identity_state.value,
            "identity_confidence": self.identity_confidence,
            "aliases": [a.as_dict() for a in self.aliases],
            "identifiers": [i.as_dict() for i in self.identifiers],
            "related_ids": list(self.related_ids),
            "source_refs": [s.as_dict() for s in self.source_refs],
            "evidence_refs": [e.as_dict() for e in self.evidence_refs],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "version": self.version,
            "metadata": dict(self.metadata),
        }

    def with_updates(self, **changes: Any) -> "KnowledgeEntity":
        changes.setdefault("updated_at", utcnow_iso())
        changes.setdefault("version", self.version + 1)
        return dc_replace(self, **changes)


@dataclass(frozen=True)
class EntityMerge:
    """Auditable, reversible merge decision (originals preserved)."""

    merge_id: str
    winner_id: str
    loser_id: str
    method: str
    confidence: float | None
    state: str                       # MergeState value
    reason: str
    evidence_refs: tuple[KnowledgeEvidenceRef, ...] = ()
    created_at: str = field(default_factory=utcnow_iso)
    decided_at: str | None = None
    actor: str = "system"
    history: tuple[Mapping[str, Any], ...] = ()

    @classmethod
    def create(cls, winner_id: str, loser_id: str, *, method: str,
               reason: str, confidence: float | None = None,
               state: str = "applied",
               evidence_refs: tuple[KnowledgeEvidenceRef, ...] = (),
               actor: str = "system") -> "EntityMerge":
        if winner_id == loser_id:
            raise ValueError("cannot merge an entity with itself")
        ts = utcnow_iso()
        merge_id = _digest_id(
            "mrg", {"w": winner_id, "l": loser_id, "t": ts,
                    "reason": reason})
        return cls(merge_id=merge_id, winner_id=winner_id,
                   loser_id=loser_id, method=method,
                   confidence=confidence, state=state, reason=reason,
                   evidence_refs=tuple(evidence_refs),
                   created_at=ts, decided_at=ts, actor=actor,
                   history=({"at": ts, "state": state,
                             "reason": reason},))

    def transition(self, state: str, *, reason: str,
                   actor: str = "system") -> "EntityMerge":
        entry = {"at": utcnow_iso(), "state": state, "reason": reason,
                 "actor": actor}
        return dc_replace(
            self, state=state, decided_at=entry["at"], actor=actor,
            reason=reason if reason else self.reason,
            history=self.history + (entry,))

    def as_dict(self) -> dict[str, Any]:
        return {"merge_id": self.merge_id, "winner_id": self.winner_id,
                "loser_id": self.loser_id, "method": self.method,
                "confidence": self.confidence, "state": self.state,
                "reason": self.reason,
                "evidence_refs": [e.as_dict() for e in self.evidence_refs],
                "created_at": self.created_at,
                "decided_at": self.decided_at, "actor": self.actor,
                "history": [dict(h) for h in self.history]}


# ---------------------------------------------------------------------------
# fact memory
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeFact:
    """Structured fact about a subject (entity/event/…)."""

    fact_id: str
    subject_id: str
    predicate: str
    object_value: str | None        # decimal string / text / ref id
    data_type: FactDataType
    units: str | None = None
    currency: str | None = None
    valid_from: str | None = None   # valid time
    valid_to: str | None = None
    recorded_at: str = field(default_factory=utcnow_iso)  # system time
    source_refs: tuple[KnowledgeSourceRef, ...] = ()
    evidence_refs: tuple[KnowledgeEvidenceRef, ...] = ()
    claim_refs: tuple[str, ...] = ()
    verification_state: str = "unverified"
    assessment: KnowledgeAssessment = field(
        default_factory=KnowledgeAssessment)
    status: KnowledgeStatus = KnowledgeStatus.ACTIVE
    version: int = 1
    superseded_by: str | None = None
    supersession_reason: str | None = None
    review_state: ReviewState = ReviewState.NONE
    derivation: KnowledgeDerivation | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.fact_id:
            raise ValueError("fact_id required")
        _check_text(self.subject_id, "subject_id", 256)
        pred = _check_text(self.predicate, "predicate", 128)
        if pred != pred.strip().lower():
            raise ValueError("predicate must be lowercase")
        if self.data_type is FactDataType.DECIMAL and self.object_value \
                is not None:
            try:
                from decimal import Decimal, InvalidOperation
                Decimal(str(self.object_value))
            except (InvalidOperation, ValueError) as exc:
                raise ValueError(
                    f"decimal fact value invalid: "
                    f"{self.object_value!r}") from exc
        if self.object_value is not None and len(str(self.object_value)) \
                > 4096:
            raise ValueError("object_value exceeds 4096 chars")
        # currency normalization (uppercase 3-letter when present)
        if self.currency:
            cur = str(self.currency).strip().upper()
            object.__setattr__(self, "currency", cur)
        # validity interval sanity
        if self.valid_from and self.valid_to:
            vf = parse_ts(self.valid_from, field_name="valid_from")
            vt = parse_ts(self.valid_to, field_name="valid_to")
            if vf and vt and vt <= vf:
                raise ValueError("valid_to must be after valid_from")
        # verification state vocabulary comes from omar_evidence
        object.__setattr__(
            self, "verification_state",
            normalize_verification_state(self.verification_state))
        # enum coercion for status / review_state (accepts raw strings)
        if not isinstance(self.status, KnowledgeStatus):
            object.__setattr__(self, "status",
                               KnowledgeStatus.coerce(self.status))
        if not isinstance(self.review_state, ReviewState):
            object.__setattr__(self, "review_state",
                               ReviewState.coerce(self.review_state))
        _jsonable(dict(self.metadata))

    @classmethod
    def create(cls, subject_id: str, predicate: str,
               value: Any = None,
               *, data_type: FactDataType | str = FactDataType.STRING,
               fact_id: str | None = None,
               units: str | None = None, currency: str | None = None,
               valid_from: str | None = None,
               valid_to: str | None = None,
               recorded_at: str | None = None,
               source_refs: tuple[KnowledgeSourceRef, ...] = (),
               evidence_refs: tuple[KnowledgeEvidenceRef, ...] = (),
               claim_refs: tuple[str, ...] = (),
               verification_state: str = "unverified",
               assessment: KnowledgeAssessment | None = None,
               derivation: KnowledgeDerivation | None = None,
               review_state: ReviewState = ReviewState.NONE,
               metadata: Mapping[str, Any] | None = None,
               ) -> "KnowledgeFact":
        dtype = (data_type if isinstance(data_type, FactDataType)
                 else FactDataType.coerce(str(data_type)))
        obj: str | None
        if value is None:
            obj = None
            if dtype is FactDataType.DECIMAL:
                obj = None            # missing ≠ 0
        else:
            obj = str(value)
        pred = str(predicate).strip().lower()
        vf = iso(valid_from, field_name="valid_from")
        vt = iso(valid_to, field_name="valid_to")
        rec = iso(recorded_at, field_name="recorded_at") or utcnow_iso()
        if fact_id is None:
            fact_id = _digest_id("fact", {
                "s": subject_id, "p": pred, "o": obj, "t": dtype.value,
                "u": units, "c": currency, "vf": vf, "vt": vt,
            })
        ev_objs = tuple(
            e if isinstance(e, KnowledgeEvidenceRef)
            else (KnowledgeEvidenceRef(**dict(e))
                  if isinstance(e, Mapping)
                  else KnowledgeEvidenceRef(evidence_id=str(e)))
            for e in evidence_refs)
        src_objs = tuple(
            sc if isinstance(sc, KnowledgeSourceRef)
            else (KnowledgeSourceRef(**dict(sc))
                  if isinstance(sc, Mapping)
                  else KnowledgeSourceRef(source_id=str(sc)))
            for sc in source_refs)
        return cls(
            fact_id=fact_id, subject_id=str(subject_id), predicate=pred,
            object_value=obj, data_type=dtype, units=units,
            currency=currency, valid_from=vf, valid_to=vt,
            recorded_at=rec, source_refs=src_objs,
            evidence_refs=ev_objs,
            claim_refs=tuple(claim_refs),
            verification_state=verification_state,
            assessment=assessment or KnowledgeAssessment(),
            derivation=derivation,
            review_state=review_state,
            metadata=dict(metadata or {}),
        )

    @property
    def value_decimal(self) -> Any:
        """Parsed Decimal or ``None`` (never 0 for missing)."""
        if self.object_value is None:
            return None
        if self.data_type is not FactDataType.DECIMAL:
            return None
        from decimal import Decimal
        return Decimal(str(self.object_value))

    @property
    def content_digest(self) -> str:
        return content_hash({
            "fact_id": self.fact_id, "s": self.subject_id,
            "p": self.predicate, "o": self.object_value,
            "t": self.data_type.value, "u": self.units,
            "c": self.currency, "vf": self.valid_from,
            "vt": self.valid_to, "v": self.version,
            "st": self.status.value, "vs": self.verification_state,
        })

    def is_valid_at(self, at: str) -> bool:
        """Valid-time check (aware ISO strings compare lexicographically)."""
        if self.valid_from and at < self.valid_from:
            return False
        if self.valid_to and at >= self.valid_to:
            return False
        return True

    def as_dict(self) -> dict[str, Any]:
        return {
            "fact_id": self.fact_id, "subject_id": self.subject_id,
            "predicate": self.predicate, "object_value": self.object_value,
            "data_type": self.data_type.value, "units": self.units,
            "currency": self.currency, "valid_from": self.valid_from,
            "valid_to": self.valid_to, "recorded_at": self.recorded_at,
            "source_refs": [s.as_dict() for s in self.source_refs],
            "evidence_refs": [e.as_dict() for e in self.evidence_refs],
            "claim_refs": list(self.claim_refs),
            "verification_state": self.verification_state,
            "assessment": self.assessment.as_dict(),
            "status": self.status.value, "version": self.version,
            "superseded_by": self.superseded_by,
            "supersession_reason": self.supersession_reason,
            "review_state": self.review_state.value,
            "derivation": (self.derivation.as_dict()
                           if self.derivation else None),
            "metadata": dict(self.metadata),
        }

    def revise(self, **changes: Any) -> "KnowledgeFact":
        """New version of this fact (history kept by the store)."""
        changes.setdefault("version", self.version + 1)
        changes.setdefault("recorded_at", utcnow_iso())
        return dc_replace(self, **changes)


# ---------------------------------------------------------------------------
# relationship memory
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeRelationship:
    rel_id: str
    from_id: str
    to_id: str
    rel_type: str
    valid_from: str | None = None
    valid_to: str | None = None
    status: KnowledgeStatus = KnowledgeStatus.ACTIVE
    evidence_refs: tuple[KnowledgeEvidenceRef, ...] = ()
    source_refs: tuple[KnowledgeSourceRef, ...] = ()
    properties: Mapping[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utcnow_iso)
    updated_at: str = field(default_factory=utcnow_iso)
    version: int = 1

    def __post_init__(self) -> None:
        if not self.from_id or not self.to_id:
            raise ValueError("from_id and to_id required")
        if self.from_id == self.to_id:
            raise ValueError("self-relationships are not allowed")
        rt = RelationshipType.coerce(self.rel_type)
        object.__setattr__(self, "rel_type", rt)
        if self.valid_from and self.valid_to:
            vf = parse_ts(self.valid_from, field_name="valid_from")
            vt = parse_ts(self.valid_to, field_name="valid_to")
            if vf and vt and vt <= vf:
                raise ValueError("valid_to must be after valid_from")
        _jsonable(dict(self.properties))

    @classmethod
    def create(cls, from_id: str, to_id: str,
               rel_type: RelationshipType | str, *,
               rel_id: str | None = None,
               valid_from: str | None = None,
               valid_to: str | None = None,
               evidence_refs: tuple[KnowledgeEvidenceRef, ...] = (),
               source_refs: tuple[KnowledgeSourceRef, ...] = (),
               properties: Mapping[str, Any] | None = None,
               ) -> "KnowledgeRelationship":
        rt = RelationshipType.coerce(rel_type)
        vf = iso(valid_from, field_name="valid_from")
        vt = iso(valid_to, field_name="valid_to")
        if rel_id is None:
            rel_id = _digest_id("rel", {
                "f": from_id, "t": to_id, "r": rt, "vf": vf, "vt": vt,
            })
        return cls(rel_id=rel_id, from_id=str(from_id),
                   to_id=str(to_id), rel_type=rt, valid_from=vf,
                   valid_to=vt, evidence_refs=tuple(evidence_refs),
                   source_refs=tuple(source_refs),
                   properties=dict(properties or {}))

    @property
    def content_digest(self) -> str:
        return content_hash({
            "rel_id": self.rel_id, "f": self.from_id, "t": self.to_id,
            "r": self.rel_type, "vf": self.valid_from,
            "vt": self.valid_to, "st": self.status.value,
            "v": self.version,
        })

    def is_valid_at(self, at: str) -> bool:
        if self.valid_from and at < self.valid_from:
            return False
        if self.valid_to and at >= self.valid_to:
            return False
        return True

    def as_dict(self) -> dict[str, Any]:
        return {
            "rel_id": self.rel_id, "from_id": self.from_id,
            "to_id": self.to_id, "rel_type": self.rel_type,
            "valid_from": self.valid_from, "valid_to": self.valid_to,
            "status": self.status.value,
            "evidence_refs": [e.as_dict() for e in self.evidence_refs],
            "source_refs": [s.as_dict() for s in self.source_refs],
            "properties": dict(self.properties),
            "created_at": self.created_at, "updated_at": self.updated_at,
            "version": self.version,
        }

    def invalidate(self, *, at: str | None = None,
                   reason: str = "") -> "KnowledgeRelationship":
        when = at or utcnow_iso()
        return dc_replace(
            self, status=KnowledgeStatus.INVALIDATED, valid_to=when,
            version=self.version + 1, updated_at=when,
            properties={**dict(self.properties),
                        "invalidated_reason": reason})


# ---------------------------------------------------------------------------
# event memory
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeEvent:
    event_id: str
    event_type: EventCategory
    title: str
    occurred_at: str                # valid time (when it happened)
    published_at: str | None = None
    recorded_at: str = field(default_factory=utcnow_iso)  # system time
    dedup_key: str | None = None
    entity_ids: tuple[str, ...] = ()
    instrument_ids: tuple[str, ...] = ()
    evidence_refs: tuple[KnowledgeEvidenceRef, ...] = ()
    source_refs: tuple[KnowledgeSourceRef, ...] = ()
    status: KnowledgeStatus = KnowledgeStatus.ACTIVE
    version: int = 1
    revision_of: str | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _check_text(self.title, "title", 512)
        parse_ts(self.occurred_at, field_name="occurred_at")
        if self.published_at:
            parse_ts(self.published_at, field_name="published_at")
        _jsonable(dict(self.payload))

    @classmethod
    def create(cls, event_type: EventCategory | str, title: str,
               occurred_at: str, *,
               event_id: str | None = None,
               published_at: str | None = None,
               recorded_at: str | None = None,
               dedup_key: str | None = None,
               entity_ids: tuple[str, ...] = (),
               instrument_ids: tuple[str, ...] = (),
               evidence_refs: tuple[KnowledgeEvidenceRef, ...] = (),
               source_refs: tuple[KnowledgeSourceRef, ...] = (),
               payload: Mapping[str, Any] | None = None,
               revision_of: str | None = None,
               ) -> "KnowledgeEvent":
        etype = EventCategory.coerce(event_type)
        occ = iso(occurred_at, field_name="occurred_at") or utcnow_iso()
        pub = iso(published_at, field_name="published_at")
        rec = iso(recorded_at, field_name="recorded_at") or utcnow_iso()
        if dedup_key is None:
            dedup_key = content_hash({
                "t": etype.value, "title": title.strip().lower(),
                "occ": occ, "ents": sorted(entity_ids),
            })[:32]
        if event_id is None:
            event_id = _digest_id("evt", {"dk": dedup_key})
        return cls(
            event_id=event_id, event_type=etype,
            title=_check_text(title, "title", 512), occurred_at=occ,
            published_at=pub, recorded_at=rec, dedup_key=dedup_key,
            entity_ids=tuple(entity_ids),
            instrument_ids=tuple(instrument_ids),
            evidence_refs=tuple(evidence_refs),
            source_refs=tuple(source_refs),
            payload=dict(payload or {}),
            revision_of=revision_of,
        )

    @property
    def content_digest(self) -> str:
        return content_hash({
            "event_id": self.event_id, "t": self.event_type.value,
            "title": self.title, "occ": self.occurred_at,
            "pub": self.published_at, "v": self.version,
            "ents": sorted(self.entity_ids),
        })

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type.value, "title": self.title,
            "occurred_at": self.occurred_at,
            "published_at": self.published_at,
            "recorded_at": self.recorded_at,
            "dedup_key": self.dedup_key,
            "entity_ids": list(self.entity_ids),
            "instrument_ids": list(self.instrument_ids),
            "evidence_refs": [e.as_dict() for e in self.evidence_refs],
            "source_refs": [s.as_dict() for s in self.source_refs],
            "status": self.status.value, "version": self.version,
            "revision_of": self.revision_of,
            "payload": dict(self.payload),
        }


# ---------------------------------------------------------------------------
# analytical memory
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeAnalysis:
    """A previous analytical conclusion — never a current fact."""

    analysis_id: str
    analysis_type: AnalysisType
    title: str
    subject_ids: tuple[str, ...] = ()
    input_refs: tuple[str, ...] = ()
    evidence_refs: tuple[KnowledgeEvidenceRef, ...] = ()
    claim_refs: tuple[str, ...] = ()
    methodology_version: str = "1.0"
    assumptions: tuple[str, ...] = ()
    evaluated_at: str = field(default_factory=utcnow_iso)
    model_info: Mapping[str, Any] | None = None
    outputs: Mapping[str, Any] = field(default_factory=dict)
    limitations: str | None = None
    verification_state: str = "unverified"
    reproducibility: Mapping[str, Any] = field(default_factory=dict)
    status: KnowledgeStatus = KnowledgeStatus.ACTIVE
    version: int = 1
    created_at: str = field(default_factory=utcnow_iso)

    def __post_init__(self) -> None:
        _check_text(self.title, "title", 512)
        parse_ts(self.evaluated_at, field_name="evaluated_at")
        object.__setattr__(
            self, "verification_state",
            normalize_verification_state(self.verification_state))
        _jsonable(dict(self.outputs))
        _jsonable(dict(self.reproducibility))

    @classmethod
    def create(cls, analysis_type: AnalysisType | str, title: str, *,
               analysis_id: str | None = None,
               subject_ids: tuple[str, ...] = (),
               input_refs: tuple[str, ...] = (),
               evidence_refs: tuple[KnowledgeEvidenceRef, ...] = (),
               claim_refs: tuple[str, ...] = (),
               methodology_version: str = "1.0",
               assumptions: tuple[str, ...] = (),
               evaluated_at: str | None = None,
               model_info: Mapping[str, Any] | None = None,
               outputs: Mapping[str, Any] | None = None,
               limitations: str | None = None,
               verification_state: str = "unverified",
               reproducibility: Mapping[str, Any] | None = None,
               ) -> "KnowledgeAnalysis":
        atype = AnalysisType.coerce(analysis_type)
        ev = iso(evaluated_at, field_name="evaluated_at") or utcnow_iso()
        if analysis_id is None:
            analysis_id = _digest_id("ana", {
                "t": atype.value, "title": title.strip().lower(),
                "ev": ev, "ents": sorted(subject_ids),
            })
        return cls(
            analysis_id=analysis_id, analysis_type=atype,
            title=_check_text(title, "title", 512),
            subject_ids=tuple(subject_ids),
            input_refs=tuple(input_refs),
            evidence_refs=tuple(evidence_refs),
            claim_refs=tuple(claim_refs),
            methodology_version=str(methodology_version),
            assumptions=tuple(assumptions), evaluated_at=ev,
            model_info=(dict(model_info) if model_info else None),
            outputs=dict(outputs or {}), limitations=limitations,
            verification_state=verification_state,
            reproducibility=dict(reproducibility or {}),
            created_at=ev,
        )

    @property
    def content_digest(self) -> str:
        return content_hash({
            "analysis_id": self.analysis_id,
            "t": self.analysis_type.value, "title": self.title,
            "mv": self.methodology_version, "ev": self.evaluated_at,
            "subjects": sorted(self.subject_ids),
        })

    def as_dict(self) -> dict[str, Any]:
        return {
            "analysis_id": self.analysis_id,
            "analysis_type": self.analysis_type.value,
            "title": self.title, "subject_ids": list(self.subject_ids),
            "input_refs": list(self.input_refs),
            "evidence_refs": [e.as_dict() for e in self.evidence_refs],
            "claim_refs": list(self.claim_refs),
            "methodology_version": self.methodology_version,
            "assumptions": list(self.assumptions),
            "evaluated_at": self.evaluated_at,
            "model_info": (dict(self.model_info)
                           if self.model_info else None),
            "outputs": dict(self.outputs),
            "limitations": self.limitations,
            "verification_state": self.verification_state,
            "reproducibility": dict(self.reproducibility),
            "status": self.status.value, "version": self.version,
            "created_at": self.created_at,
        }


# ---------------------------------------------------------------------------
# operational memory (observations)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeObservation:
    """Operational/diagnostic observation (secrets redacted on write)."""

    observation_id: str
    kind: ObservationKind
    subject: str
    metric: str
    value: str | None
    observed_at: str = field(default_factory=utcnow_iso)
    valid_at: str | None = None
    evidence_refs: tuple[KnowledgeEvidenceRef, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _check_text(self.subject, "subject", 256)
        _check_text(self.metric, "metric", 128)
        if self.value is not None and len(str(self.value)) > 2048:
            raise ValueError("observation value exceeds 2048 chars")
        _jsonable(dict(self.metadata))

    @classmethod
    def create(cls, kind: ObservationKind | str, subject: str,
               metric: str, value: Any = None, *,
               observation_id: str | None = None,
               observed_at: str | None = None,
               evidence_refs: tuple[KnowledgeEvidenceRef, ...] = (),
               metadata: Mapping[str, Any] | None = None,
               ) -> "KnowledgeObservation":
        k = ObservationKind.coerce(kind)
        when = iso(observed_at, field_name="observed_at") or utcnow_iso()
        if observation_id is None:
            observation_id = _digest_id("obs", {
                "k": k.value, "s": subject, "m": metric,
                "v": None if value is None else str(value),
                "at": when,
            })
        return cls(
            observation_id=observation_id, kind=k,
            subject=str(subject), metric=str(metric),
            value=(None if value is None else str(value)),
            observed_at=when, evidence_refs=tuple(evidence_refs),
            metadata=dict(metadata or {}),
        )

    @property
    def content_digest(self) -> str:
        return content_hash({
            "observation_id": self.observation_id,
            "k": self.kind.value, "s": self.subject,
            "m": self.metric, "v": self.value, "at": self.observed_at,
        })

    def as_dict(self) -> dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "kind": self.kind.value, "subject": self.subject,
            "metric": self.metric, "value": self.value,
            "observed_at": self.observed_at, "valid_at": self.valid_at,
            "evidence_refs": [e.as_dict() for e in self.evidence_refs],
            "metadata": dict(self.metadata),
        }


# ---------------------------------------------------------------------------
# revisions / snapshots / collections / task context
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KnowledgeRevision:
    """Append-only version snapshot for any knowledge object."""

    revision_id: str
    object_type: str                # entity|fact|relationship|event|…
    object_id: str
    version: int
    change_kind: ChangeKind
    snapshot: Mapping[str, Any]
    changed_fields: tuple[str, ...] = ()
    changed_at: str = field(default_factory=utcnow_iso)
    actor: str = "system"
    note: str | None = None

    @classmethod
    def create(cls, object_type: str, object_id: str, version: int,
               change_kind: ChangeKind | str, snapshot: Mapping[str, Any],
               *, changed_fields: tuple[str, ...] = (),
               actor: str = "system", note: str | None = None,
               changed_at: str | None = None,
               ) -> "KnowledgeRevision":
        ck = change_kind if isinstance(change_kind, ChangeKind) \
            else ChangeKind.coerce(str(change_kind))
        _jsonable(dict(snapshot))
        rid = content_hash({
            "t": object_type, "o": object_id, "v": version,
            "k": ck.value, "at": utcnow_iso(),
        })[:32]
        return cls(revision_id=f"rev-{rid}", object_type=object_type,
                   object_id=object_id, version=int(version),
                   change_kind=ck, snapshot=dict(snapshot),
                   changed_fields=tuple(changed_fields),
                   changed_at=(changed_at or utcnow_iso()),
                   actor=actor, note=note)

    def as_dict(self) -> dict[str, Any]:
        return {"revision_id": self.revision_id,
                "object_type": self.object_type,
                "object_id": self.object_id, "version": self.version,
                "change_kind": self.change_kind.value,
                "snapshot": dict(self.snapshot),
                "changed_fields": list(self.changed_fields),
                "changed_at": self.changed_at, "actor": self.actor,
                "note": self.note}


@dataclass(frozen=True)
class KnowledgeSnapshot:
    """Reproducible as-of set with content digest."""

    snapshot_id: str
    scope: str                      # entity | facts | relationships | …
    subject: str | None
    as_of: str
    mode: str                       # valid | system
    digest: str
    rows: tuple[Mapping[str, Any], ...] = ()
    created_at: str = field(default_factory=utcnow_iso)

    def as_dict(self, *, include_rows: bool = True) -> dict[str, Any]:
        out = {"snapshot_id": self.snapshot_id, "scope": self.scope,
               "subject": self.subject, "as_of": self.as_of,
               "mode": self.mode, "digest": self.digest,
               "row_count": len(self.rows),
               "created_at": self.created_at}
        if include_rows:
            out["rows"] = [dict(r) for r in self.rows]
        return out


@dataclass(frozen=True)
class KnowledgeCollection:
    """Workspace referencing canonical objects (never a source of truth)."""

    collection_id: str
    name: str
    description: str = ""
    tags: tuple[str, ...] = ()
    access_policy: Mapping[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utcnow_iso)
    updated_at: str = field(default_factory=utcnow_iso)
    version: int = 1

    def __post_init__(self) -> None:
        _check_text(self.name, "name", 256)
        if len(self.description) > 4096:
            raise ValueError("description exceeds 4096 chars")
        _jsonable(dict(self.access_policy))

    @classmethod
    def create(cls, name: str, *, collection_id: str | None = None,
               description: str = "", tags: tuple[str, ...] = (),
               access_policy: Mapping[str, Any] | None = None,
               ) -> "KnowledgeCollection":
        if collection_id is None:
            collection_id = _digest_id(
                "col", {"name": name.strip().lower()})
        return cls(collection_id=collection_id, name=name,
                   description=description, tags=tuple(tags),
                   access_policy=dict(access_policy or {}))

    @property
    def content_digest(self) -> str:
        return content_hash({
            "collection_id": self.collection_id, "name": self.name,
            "description": self.description,
            "tags": sorted(self.tags), "version": self.version,
        })

    def as_dict(self) -> dict[str, Any]:
        return {"collection_id": self.collection_id, "name": self.name,
                "description": self.description,
                "tags": list(self.tags),
                "access_policy": dict(self.access_policy),
                "created_at": self.created_at,
                "updated_at": self.updated_at, "version": self.version}


@dataclass(frozen=True)
class TaskContext:
    """Short-lived task-scoped context — never durable knowledge."""

    task_id: str
    workspace: str
    objective: str
    entity_ids: tuple[str, ...] = ()
    preferences: Mapping[str, Any] = field(default_factory=dict)
    intermediate: Mapping[str, Any] = field(default_factory=dict)
    state: str = "active"           # active | completed | expired
    created_at: str = field(default_factory=utcnow_iso)
    updated_at: str = field(default_factory=utcnow_iso)
    expires_at: str | None = None

    def __post_init__(self) -> None:
        _check_text(self.objective, "objective", 4096)
        _check_text(self.workspace, "workspace", 128)
        _jsonable(dict(self.preferences))
        _jsonable(dict(self.intermediate))
        if self.expires_at:
            parse_ts(self.expires_at, field_name="expires_at")

    @classmethod
    def create(cls, workspace: str, objective: str, *,
               task_id: str | None = None,
               entity_ids: tuple[str, ...] = (),
               preferences: Mapping[str, Any] | None = None,
               expires_at: str | None = None,
               ) -> "TaskContext":
        if task_id is None:
            task_id = _digest_id("task", {
                "w": workspace, "o": objective.strip(),
                "at": utcnow_iso(),
            })
        return cls(task_id=task_id, workspace=workspace,
                   objective=objective, entity_ids=tuple(entity_ids),
                   preferences=dict(preferences or {}),
                   expires_at=expires_at)

    def as_dict(self) -> dict[str, Any]:
        return {"task_id": self.task_id, "workspace": self.workspace,
                "objective": self.objective,
                "entity_ids": list(self.entity_ids),
                "preferences": dict(self.preferences),
                "intermediate": dict(self.intermediate),
                "state": self.state, "created_at": self.created_at,
                "updated_at": self.updated_at,
                "expires_at": self.expires_at}


# re-export admission policy for convenience (models are the API face)
__all__ += ["AdmissionPolicy", "ChangeKind", "EntityType",
            "EventCategory", "FactDataType", "KnowledgeStatus",
            "ObservationKind", "RelationshipType", "ReviewState",
            "AnalysisType"]
