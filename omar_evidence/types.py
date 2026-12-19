"""Enumerations and small value types for the evidence & truth layer.

String enums mirror the Phase 1.4 convention (``str, Enum``) so values
serialize directly into JSON and SQLite TEXT columns.
"""

from __future__ import annotations

from enum import Enum


class EvidenceType(str, Enum):
    """What kind of thing an evidence record is.

    ``origin_of`` classifies every type into the three trust buckets
    the mission requires: original evidence, derived evidence, and
    model-generated hypotheses.
    """

    REGULATORY_FILING = "regulatory_filing"
    COMPANY_DISCLOSURE = "company_disclosure"
    FINANCIAL_STATEMENT = "financial_statement"
    MARKET_OBSERVATION = "market_observation"
    ECONOMIC_INDICATOR = "economic_indicator"
    CENTRAL_BANK_PUBLICATION = "central_bank_publication"
    OFFICIAL_ANNOUNCEMENT = "official_announcement"
    NEWS_METADATA = "news_metadata"
    RESEARCH_REPORT = "research_report"
    HISTORICAL_RECORD = "historical_record"
    DERIVED_CALCULATION = "derived_calculation"
    MODEL_HYPOTHESIS = "model_hypothesis"
    USER_SUPPLIED = "user_supplied"
    INTERNAL_OBSERVATION = "internal_observation"

    @property
    def origin(self) -> str:
        """``original`` | ``derived`` | ``model`` — trust bucket."""
        if self is EvidenceType.DERIVED_CALCULATION:
            return "derived"
        if self is EvidenceType.MODEL_HYPOTHESIS:
            return "model"
        return "original"


#: Evidence types that may never corroborate a claim into VERIFIED
#: (a model cannot verify itself).
MODEL_ORIGIN_TYPES = frozenset({EvidenceType.MODEL_HYPOTHESIS})


class IntegrityStatus(str, Enum):
    VALID = "valid"
    MISSING_HASH = "missing_hash"
    MISMATCH = "mismatch"
    UNKNOWN = "unknown"


class ContentClass(str, Enum):
    """Retention/copyright classification of stored content."""

    PUBLIC = "public"
    METADATA_ONLY = "metadata_only"
    RESTRICTED = "restricted"
    COPYRIGHTED = "copyrighted"
    INTERNAL = "internal"


class ClaimCategory(str, Enum):
    MARKET_DATA = "market_data"
    FUNDAMENTAL = "fundamental"
    ECONOMIC = "economic"
    DISCLOSURE = "disclosure"
    NEWS = "news"
    SHARIAH = "shariah"
    PROVENANCE = "provenance"
    COMPARATIVE = "comparative"


class VerificationStatus(str, Enum):
    """Claim assessment states (explicit, ordered worst→best).

    The mission's 11 states.  ``UNVERIFIED`` is the default for a
    claim that has never been assessed; ``INSUFFICIENT_EVIDENCE``
    means it *was* assessed and no admissible evidence existed.
    """

    VERIFIED = "verified"
    STRONGLY_SUPPORTED = "strongly_supported"
    SUPPORTED = "supported"
    PARTIALLY_SUPPORTED = "partially_supported"
    DISPUTED = "disputed"
    CONTRADICTED = "contradicted"
    UNVERIFIED = "unverified"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    OUTDATED = "outdated"
    INVALID_EVIDENCE = "invalid_evidence"
    NOT_APPLICABLE = "not_applicable"


#: Precise transition rules: which status may follow which.
#: ``UNVERIFIED`` (never assessed) may move anywhere on first
#: assessment; assessed states move only along explicit edges.
STATUS_TRANSITIONS: dict[VerificationStatus, frozenset[VerificationStatus]] = {
    VerificationStatus.UNVERIFIED: frozenset(VerificationStatus),
    VerificationStatus.INSUFFICIENT_EVIDENCE: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.INSUFFICIENT_EVIDENCE,
        VerificationStatus.PARTIALLY_SUPPORTED,
        VerificationStatus.SUPPORTED,
        VerificationStatus.STRONGLY_SUPPORTED,
        VerificationStatus.VERIFIED,
        VerificationStatus.DISPUTED,
        VerificationStatus.CONTRADICTED,
        VerificationStatus.OUTDATED,
        VerificationStatus.INVALID_EVIDENCE,
        VerificationStatus.NOT_APPLICABLE,
    }),
    VerificationStatus.INVALID_EVIDENCE: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.INVALID_EVIDENCE,
        VerificationStatus.INSUFFICIENT_EVIDENCE,
        VerificationStatus.NOT_APPLICABLE,
    }),
    VerificationStatus.NOT_APPLICABLE: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.NOT_APPLICABLE,
    }),
    VerificationStatus.OUTDATED: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.OUTDATED,
        VerificationStatus.SUPPORTED,
        VerificationStatus.STRONGLY_SUPPORTED,
        VerificationStatus.VERIFIED,
        VerificationStatus.PARTIALLY_SUPPORTED,
        VerificationStatus.DISPUTED,
        VerificationStatus.CONTRADICTED,
        VerificationStatus.INSUFFICIENT_EVIDENCE,
        VerificationStatus.NOT_APPLICABLE,
    }),
    VerificationStatus.PARTIALLY_SUPPORTED: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.PARTIALLY_SUPPORTED,
        VerificationStatus.SUPPORTED,
        VerificationStatus.STRONGLY_SUPPORTED,
        VerificationStatus.VERIFIED,
        VerificationStatus.DISPUTED,
        VerificationStatus.CONTRADICTED,
        VerificationStatus.OUTDATED,
        VerificationStatus.INSUFFICIENT_EVIDENCE,
        VerificationStatus.INVALID_EVIDENCE,
        VerificationStatus.NOT_APPLICABLE,
    }),
    VerificationStatus.SUPPORTED: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.SUPPORTED,
        VerificationStatus.STRONGLY_SUPPORTED,
        VerificationStatus.VERIFIED,
        VerificationStatus.PARTIALLY_SUPPORTED,
        VerificationStatus.DISPUTED,
        VerificationStatus.CONTRADICTED,
        VerificationStatus.OUTDATED,
        VerificationStatus.INSUFFICIENT_EVIDENCE,
        VerificationStatus.INVALID_EVIDENCE,
        VerificationStatus.NOT_APPLICABLE,
    }),
    VerificationStatus.STRONGLY_SUPPORTED: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.STRONGLY_SUPPORTED,
        VerificationStatus.VERIFIED,
        VerificationStatus.SUPPORTED,
        VerificationStatus.PARTIALLY_SUPPORTED,
        VerificationStatus.DISPUTED,
        VerificationStatus.CONTRADICTED,
        VerificationStatus.OUTDATED,
        VerificationStatus.INVALID_EVIDENCE,
        VerificationStatus.NOT_APPLICABLE,
    }),
    VerificationStatus.VERIFIED: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.VERIFIED,
        VerificationStatus.STRONGLY_SUPPORTED,
        VerificationStatus.SUPPORTED,
        VerificationStatus.DISPUTED,
        VerificationStatus.CONTRADICTED,
        VerificationStatus.OUTDATED,
        VerificationStatus.INVALID_EVIDENCE,
        VerificationStatus.NOT_APPLICABLE,
    }),
    VerificationStatus.DISPUTED: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.DISPUTED,
        VerificationStatus.CONTRADICTED,
        VerificationStatus.SUPPORTED,
        VerificationStatus.STRONGLY_SUPPORTED,
        VerificationStatus.VERIFIED,
        VerificationStatus.PARTIALLY_SUPPORTED,
        VerificationStatus.OUTDATED,
        VerificationStatus.INSUFFICIENT_EVIDENCE,
        VerificationStatus.INVALID_EVIDENCE,
        VerificationStatus.NOT_APPLICABLE,
    }),
    VerificationStatus.CONTRADICTED: frozenset({
        VerificationStatus.UNVERIFIED,
        VerificationStatus.CONTRADICTED,
        VerificationStatus.DISPUTED,
        VerificationStatus.SUPPORTED,
        VerificationStatus.STRONGLY_SUPPORTED,
        VerificationStatus.VERIFIED,
        VerificationStatus.PARTIALLY_SUPPORTED,
        VerificationStatus.OUTDATED,
        VerificationStatus.INSUFFICIENT_EVIDENCE,
        VerificationStatus.INVALID_EVIDENCE,
        VerificationStatus.NOT_APPLICABLE,
    }),
}


class ConflictState(str, Enum):
    OPEN = "open"
    UNDER_REVIEW = "under_review"
    EXPLAINED = "explained"
    RESOLVED = "resolved"
    UNRESOLVED = "unresolved"
    SUPERSEDED = "superseded"


#: Conflict lifecycle edges.  History is never destroyed: every
#: transition rewrites state + explanation in place, the original
#: competing evidence rows stay untouched.
CONFLICT_TRANSITIONS: dict[ConflictState, frozenset[ConflictState]] = {
    ConflictState.OPEN: frozenset({
        ConflictState.UNDER_REVIEW,
        ConflictState.EXPLAINED,
        ConflictState.RESOLVED,
        ConflictState.UNRESOLVED,
        ConflictState.SUPERSEDED,
    }),
    ConflictState.UNDER_REVIEW: frozenset({
        ConflictState.EXPLAINED,
        ConflictState.RESOLVED,
        ConflictState.UNRESOLVED,
        ConflictState.SUPERSEDED,
        ConflictState.OPEN,
    }),
    ConflictState.EXPLAINED: frozenset({
        ConflictState.RESOLVED,
        ConflictState.UNRESOLVED,
        ConflictState.SUPERSEDED,
        ConflictState.UNDER_REVIEW,
    }),
    ConflictState.RESOLVED: frozenset({
        ConflictState.SUPERSEDED,
        ConflictState.UNDER_REVIEW,
    }),
    ConflictState.UNRESOLVED: frozenset({
        ConflictState.UNDER_REVIEW,
        ConflictState.RESOLVED,
        ConflictState.EXPLAINED,
        ConflictState.SUPERSEDED,
    }),
    ConflictState.SUPERSEDED: frozenset({
        ConflictState.UNDER_REVIEW,
    }),
}


class ConflictCategory(str, Enum):
    VALUE_MISMATCH = "value_mismatch"
    STATEMENT_CONFLICT = "statement_conflict"
    PERIOD_CONFLICT = "period_conflict"
    PUBLICATION_DATE_CONFLICT = "publication_date_conflict"
    REVISION = "revision"
    UNIT_MISMATCH = "unit_mismatch"
    CURRENCY_MISMATCH = "currency_mismatch"
    ADJUSTMENT_MISMATCH = "adjustment_mismatch"
    ACCOUNTING_DEFINITION = "accounting_definition"
    METHODOLOGY = "methodology"
    STALENESS = "staleness"
    CLAIM_CONFLICT = "claim_conflict"
    ASSUMPTION_CONFLICT = "assumption_conflict"


class ConflictSeverity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class RelationshipType(str, Enum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    DERIVED_FROM = "derived_from"
    DUPLICATES = "duplicates"
    REVISES = "revises"
    SUPERSEDES = "supersedes"
    REFERENCES = "references"
    DEPENDS_ON = "depends_on"
    SAME_UPSTREAM_SOURCE = "same_upstream_source"
    RELATED_TO = "related_to"


class ReliabilityKind(str, Enum):
    """How a reliability dimension value was obtained."""

    MEASURED = "measured"        # observed from verification history
    ASSIGNED = "assigned"        # expert/config classification
    UNASSESSED = "unassessed"    # no data — value must be None


class IndependenceState(str, Enum):
    """Pairwise source independence — never over-claimed."""

    INDEPENDENT = "independent"
    SHARED_UPSTREAM = "shared_upstream"
    SAME_SOURCE = "same_source"
    UNKNOWN = "unknown"          # dependency not established either way


class DerivationMethod(str, Enum):
    DETERMINISTIC = "deterministic_verification"
    AI_EXTRACTION = "ai_extraction"
    USER_ASSERTION = "user_assertion"
    SYSTEM_DERIVED = "system_derived"


class EvidenceQueryMode(str, Enum):
    """Temporal query semantics (look-ahead prevention)."""

    PUBLISHED_BY = "published_by"    # was it public by then?
    POSSESSED_BY = "possessed_by"    # did WE hold it by then?


class SourceType(str, Enum):
    REGULATORY = "regulatory"
    EXCHANGE = "exchange"
    CENTRAL_BANK = "central_bank"
    COMPANY = "company"
    NEWS_PROVIDER = "news_provider"
    AGGREGATOR = "aggregator"
    RESEARCH = "research"
    USER = "user"
    SYSTEM = "system"
    UNKNOWN = "unknown"


class ReliabilityDimension(str, Enum):
    """The ten independently evaluated reliability dimensions."""

    AUTHENTICITY = "authenticity"
    AUTHORITY = "authority"
    DIRECTNESS = "directness"
    TRACEABILITY = "traceability"
    HISTORICAL_ACCURACY = "historical_accuracy"
    TIMELINESS = "timeliness"
    COMPLETENESS = "completeness"
    METHODOLOGICAL_TRANSPARENCY = "methodological_transparency"
    INDEPENDENCE = "independence"
    RELEVANCE = "relevance"


class ConflictComparability(str, Enum):
    COMPARABLE = "comparable"
    NOT_COMPARABLE = "not_comparable"
    UNKNOWN = "unknown"
