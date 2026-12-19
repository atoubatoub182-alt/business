"""Enumerations and value objects for Phase 1.6 memory & knowledge.

All enums expose stable lowercase ``value`` strings for persistence
and event payloads (project convention). Unknown strings raise
``ValueError`` at construction — callers wrap where a domain error
is more appropriate.
"""

from __future__ import annotations

from enum import Enum


class EntityType(str, Enum):
    """Canonical knowledge-entity classes."""

    COMPANY = "company"
    STOCK = "stock"
    ETF = "etf"
    INDEX = "index"
    CRYPTOCURRENCY = "cryptocurrency"
    CURRENCY = "currency"
    COMMODITY = "commodity"
    BOND = "bond"
    FUND = "fund"
    COUNTRY = "country"
    CENTRAL_BANK = "central_bank"
    REGULATOR = "regulator"
    ECONOMIC_INDICATOR = "economic_indicator"
    FINANCIAL_INSTITUTION = "financial_institution"
    PUBLIC_ORGANIZATION = "public_organization"
    EXCHANGE = "exchange"
    SECTOR = "sector"

    @classmethod
    def coerce(cls, value: "EntityType | str") -> "EntityType":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class IdentityState(str, Enum):
    """Entity identity lifecycle."""

    CANONICAL = "canonical"
    AMBIGUOUS = "ambiguous"
    MERGED_AWAY = "merged_away"

    @classmethod
    def coerce(cls, value: "IdentityState | str") -> "IdentityState":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class FactDataType(str, Enum):
    DECIMAL = "decimal"
    STRING = "string"
    BOOLEAN = "boolean"
    DATE = "date"
    TIMESTAMP = "timestamp"
    ENUM = "enum"
    REFERENCE = "reference"   # value is an entity/record id

    @classmethod
    def coerce(cls, value: "FactDataType | str") -> "FactDataType":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class KnowledgeStatus(str, Enum):
    """Generic lifecycle for facts / relationships / events."""

    ACTIVE = "active"
    SUPERSEDED = "superseded"
    INVALIDATED = "invalidated"
    ARCHIVED = "archived"

    @classmethod
    def coerce(cls, value: "KnowledgeStatus | str") -> "KnowledgeStatus":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class ReviewState(str, Enum):
    """Admission review tracking (never silent)."""

    NONE = "none"             # admitted without review requirement
    PENDING = "pending"       # stored but flagged for review
    APPROVED = "approved"
    REJECTED = "rejected"

    @classmethod
    def coerce(cls, value: "ReviewState | str") -> "ReviewState":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class RelationshipType(str, Enum):
    OWNS = "OWNS"
    SUBSIDIARY_OF = "SUBSIDIARY_OF"
    COMPETES_WITH = "COMPETES_WITH"
    SUPPLIES = "SUPPLIES"
    CUSTOMER_OF = "CUSTOMER_OF"
    LISTED_ON = "LISTED_ON"
    BELONGS_TO_SECTOR = "BELONGS_TO_SECTOR"
    EXPOSED_TO = "EXPOSED_TO"
    HOLDS = "HOLDS"
    ISSUED_BY = "ISSUED_BY"
    REGULATED_BY = "REGULATED_BY"
    CAUSED_BY = "CAUSED_BY"
    ASSOCIATED_WITH = "ASSOCIATED_WITH"
    DERIVED_FROM = "DERIVED_FROM"
    SUPPORTED_BY = "SUPPORTED_BY"
    CONTRADICTED_BY = "CONTRADICTED_BY"
    SUPERSEDES = "SUPERSEDES"
    RELATED_TO = "RELATED_TO"

    @classmethod
    def coerce(cls, value: "RelationshipType | str") -> str:
        """Return the stored string; known types normalize, custom
        types must be UPPER_SNAKE (extensible by design)."""
        if isinstance(value, cls):
            return value.value
        raw = str(value).strip().upper()
        try:
            return cls(raw).value
        except ValueError:
            if not raw or len(raw) > 64 or " " in raw:
                raise ValueError(
                    f"invalid relationship type: {value!r}") from None
            return raw


#: relationships that must carry evidence/source references
SIGNIFICANT_RELATIONSHIPS: frozenset[str] = frozenset(
    {r.value for r in RelationshipType} - {
        RelationshipType.RELATED_TO.value,
        RelationshipType.ASSOCIATED_WITH.value,
    })


class EventCategory(str, Enum):
    EARNINGS_RELEASE = "earnings_release"
    REGULATORY_FILING = "regulatory_filing"
    CORPORATE_ACTION = "corporate_action"
    MERGER_ACQUISITION = "merger_acquisition"
    LEADERSHIP_CHANGE = "leadership_change"
    PRODUCT_ANNOUNCEMENT = "product_announcement"
    ECONOMIC_RELEASE = "economic_release"
    CENTRAL_BANK_DECISION = "central_bank_decision"
    REGULATORY_CHANGE = "regulatory_change"
    MATERIAL_ANNOUNCEMENT = "material_announcement"
    CONDITION_CHANGE = "condition_change"
    OTHER = "other"

    @classmethod
    def coerce(cls, value: "EventCategory | str") -> "EventCategory":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class AnalysisType(str, Enum):
    COMPANY_ANALYSIS = "company_analysis"
    FUNDAMENTAL = "fundamental_analysis"
    VALUATION = "valuation"
    RISK = "risk_assessment"
    SCENARIO = "scenario_analysis"
    PORTFOLIO = "portfolio_research"
    BACKTEST = "strategy_backtest"
    REGIME = "market_regime"
    ECONOMIC_RESEARCH = "economic_research"
    SHARIAH_SCREENING = "shariah_screening"
    OTHER = "other"

    @classmethod
    def coerce(cls, value: "AnalysisType | str") -> "AnalysisType":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class ObservationKind(str, Enum):
    """Operational memory classes."""

    PROVIDER_AVAILABILITY = "provider_availability"
    ACQUISITION_FAILURE = "acquisition_failure"
    WORKFLOW_RESULT = "workflow_result"
    INTEGRATION_LIMITATION = "integration_limitation"
    TASK_RESULT = "task_result"
    DIAGNOSTIC = "diagnostic"

    @classmethod
    def coerce(cls, value: "ObservationKind | str") -> "ObservationKind":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class AdmissionPolicy(str, Enum):
    """How a candidate enters durable knowledge."""

    STORE_IMMEDIATELY = "store_immediately"
    STORE_UNVERIFIED = "store_unverified"
    REQUIRE_EVIDENCE = "require_evidence"
    REQUIRE_VERIFICATION = "require_verification"
    REQUIRE_REVIEW = "require_review"
    REJECT = "reject"
    TASK_CONTEXT_ONLY = "task_context_only"

    @classmethod
    def coerce(cls, value: "AdmissionPolicy | str") -> "AdmissionPolicy":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class ChangeKind(str, Enum):
    """Why a revision happened (never silent overwrites)."""

    NEW = "new"
    CORRECTED = "corrected"
    HISTORICAL_REVISION = "historical_revision"
    SOURCE_CORRECTION = "source_correction"
    INTERPRETATION = "interpretation"
    METHODOLOGY = "methodology"

    @classmethod
    def coerce(cls, value: "ChangeKind | str") -> "ChangeKind":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class ResolutionMethod(str, Enum):
    EXACT_NAME = "exact_name"
    ALIAS = "alias"
    VERIFIED_EXTERNAL_ID = "verified_external_id"
    TOKEN_SIMILARITY = "token_similarity"
    EXTERNAL_ID_CANDIDATE = "external_id_candidate"
    MANUAL = "manual"
    NONE = "none"

    @classmethod
    def coerce(cls, value: "ResolutionMethod | str") -> "ResolutionMethod":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class ResolutionState(str, Enum):
    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"
    REJECTED = "rejected"
    NEW = "new"
    MERGED = "merged"

    @classmethod
    def coerce(cls, value: "ResolutionState | str") -> "ResolutionState":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class MergeState(str, Enum):
    APPLIED = "applied"
    REJECTED = "rejected"
    REVERTED = "reverted"

    @classmethod
    def coerce(cls, value: "MergeState | str") -> "MergeState":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class TemporalMode(str, Enum):
    """Which temporal dimension an as-of query honours."""

    VALID_TIME = "valid"       # when the fact was true
    SYSTEM_TIME = "system"     # when the system learned it

    @classmethod
    def coerce(cls, value: "TemporalMode | str") -> "TemporalMode":
        if isinstance(value, cls):
            return value
        raw = str(value).strip().lower()
        if raw in ("valid_time", "valid"):
            return cls.VALID_TIME
        if raw in ("system_time", "system"):
            return cls.SYSTEM_TIME
        return cls(raw)


class RetrievalMethod(str, Enum):
    STRUCTURED = "structured"
    LEXICAL_FTS5 = "lexical_fts5"
    LEXICAL_FALLBACK = "lexical_fallback"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"


class ContextKind(str, Enum):
    RESEARCH = "research"
    COMPANY_ANALYSIS = "company_analysis"
    INSTRUMENT_ANALYSIS = "instrument_analysis"
    MARKET = "market"
    HISTORICAL = "historical"
    EVENT = "event"
    RISK = "risk"
    STRATEGY = "strategy"
    ECONOMIC = "economic"
    SHARIAH_SCREENING = "shariah_screening"
    GENERAL = "general"

    @classmethod
    def coerce(cls, value: "ContextKind | str") -> "ContextKind":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class ContextLabel(str, Enum):
    """Honest labels attached to every context item."""

    VERIFIED_FACT = "VERIFIED FACT"
    SUPPORTED_CLAIM = "SUPPORTED CLAIM"
    DISPUTED_INFORMATION = "DISPUTED INFORMATION"
    UNVERIFIED_INFORMATION = "UNVERIFIED INFORMATION"
    HISTORICAL_OBSERVATION = "HISTORICAL OBSERVATION"
    AI_HYPOTHESIS = "AI-GENERATED HYPOTHESIS"
    DERIVED_CALCULATION = "DERIVED CALCULATION"
    UNKNOWN = "UNKNOWN"


class RetentionClass(str, Enum):
    EPHEMERAL = "ephemeral"       # task context
    SHORT_TERM = "short_term"     # operational observations
    DURABLE = "durable"           # market observations, analyses
    PERMANENT = "permanent"       # entity identity, evidence-linked facts

    @classmethod
    def coerce(cls, value: "RetentionClass | str") -> "RetentionClass":
        if isinstance(value, cls):
            return value
        return cls(str(value).strip().lower())


class RetrievalScope(str, Enum):
    """Access boundary for retrieval."""

    SHARED = "shared"          # general financial knowledge
    TASK = "task"              # user/task-scoped context


# --- verification states reused from omar_evidence (no redefinition) ---
# Fact verification uses the same lowercase values as
# omar_evidence.VerificationStatus so memory never invents a parallel
# truth vocabulary.  Import is deferred to avoid a cycle at module
# import time; helpers below keep a single source of truth.

_FACT_STATES = frozenset({
    "verified", "strongly_supported", "supported", "partially_supported",
    "disputed", "contradicted", "unverified", "insufficient_evidence",
    "outdated", "invalid_evidence", "not_applicable",
})


def normalize_verification_state(value: str | None) -> str:
    """Validate/coerce a fact verification state to an evidence state."""
    raw = (value or "unverified").strip().lower()
    if raw not in _FACT_STATES:
        raise ValueError(f"unknown verification state: {value!r}")
    return raw
