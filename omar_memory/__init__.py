"""AI OMAR Ω — Memory & Knowledge Infrastructure (Phase 1.6).

Persistent, structured, queryable, versioned, evidence-linked
financial knowledge: entities, facts, relationships, events,
analytical and operational memory, ingestion, retrieval (structured /
lexical / pluggable semantic), context assembly, time travel,
controlled learning and retention — integrated with ``CoreEngine``
and built on ``omar_data`` persistence + ``omar_evidence`` truth
guarantees.
"""

from __future__ import annotations

__version__ = "1.6.0"

from .errors import (  # noqa: E402
    AdmissionRejectedError,
    CollectionError,
    CollectionNotFoundError,
    ContextAssemblyError,
    EntityAmbiguityError,
    EntityError,
    EntityMergeError,
    EntityNotFoundError,
    EntityValidationError,
    EventMemoryError,
    EventNotFoundError,
    EventValidationError,
    FactError,
    FactNotFoundError,
    FactStateError,
    FactValidationError,
    GraphMemoryError,
    GraphTraversalMemoryError,
    IngestionError,
    IngestionValidationError,
    LearningError,
    MemoryDependencyError,
    MemoryError,
    MemorySecurityError,
    PolicyMemoryError,
    RelationshipError,
    RelationshipNotFoundError,
    RelationshipValidationError,
    RetrievalError,
    RetrievalLimitError,
    RetentionError,
    TemporalMemoryError,
    UpdateError,
)
from .types import (  # noqa: E402
    AdmissionPolicy,
    AnalysisType,
    ChangeKind,
    ContextKind,
    ContextLabel,
    EntityType,
    EventCategory,
    FactDataType,
    IdentityState,
    KnowledgeStatus,
    MergeState,
    ObservationKind,
    RelationshipType,
    ResolutionMethod,
    ResolutionState,
    RetrievalMethod,
    RetrievalScope,
    RetentionClass,
    ReviewState,
    SIGNIFICANT_RELATIONSHIPS,
    TemporalMode,
    normalize_verification_state,
)
from .models import (  # noqa: E402
    ChangeKind as _ChangeKind,  # noqa: F401
    EntityAlias,
    EntityMerge,
    ExternalIdentifier,
    KnowledgeAnalysis,
    KnowledgeAssessment,
    KnowledgeCollection,
    KnowledgeConflict,
    KnowledgeDerivation,
    KnowledgeEntity,
    KnowledgeEvent,
    KnowledgeEvidenceRef,
    KnowledgeFact,
    KnowledgeObservation,
    KnowledgePolicy,
    KnowledgeRelationship,
    KnowledgeRevision,
    KnowledgeSnapshot,
    KnowledgeSourceRef,
    TaskContext,
    content_hash,
    normalize_identifier,
    normalize_name,
    normalize_token,
    utcnow_iso,
)
from .store import MemoryStore, SCHEMAS, build_match_query  # noqa: E402
from .entities import EntityRegistry  # noqa: E402
from .resolution import (  # noqa: E402
    ResolutionCandidate,
    ResolutionResult,
    EntityResolutionService,
    jaccard,
    token_set,
)
from .facts import FactRepository  # noqa: E402
from .relationships import RelationshipRepository  # noqa: E402
from .events import EventRepository  # noqa: E402
from .analysis import (  # noqa: E402
    AnalysisRepository,
    ObservationRepository,
    TaskContextRepository,
)
from .updates import (  # noqa: E402
    MemoryUpdateEngine,
    UpdateDecision,
    UpdateResult,
)
from .ingestion import (  # noqa: E402
    DEFAULT_ADMISSION_POLICIES,
    IngestionReport,
    KnowledgeIngestionPipeline,
)
from .graph import KnowledgeGraph  # noqa: E402
from .retrieval import (  # noqa: E402
    MemoryRetrievalService,
    RetrievalItem,
    RetrievalResult,
    SemanticSearchService,
)
from .context import (  # noqa: E402
    ContextAssemblyService,
    ContextBundle,
    ContextItem,
    label_for,
)
from .temporal import TemporalMemoryService  # noqa: E402
from .learning import (  # noqa: E402
    AdmissionOutcome,
    AdmissionPolicy,
    LearningPattern,
    MemoryLearningService,
)
from .retention import (  # noqa: E402
    DEFAULT_RETENTION,
    CleanupReport,
    RetentionService,
)
from .collections import CollectionService  # noqa: E402
from .monitor import MemoryMonitor  # noqa: E402
from .audit import MemoryAuditService  # noqa: E402
from .module import SERVICE_IDS, MemoryKnowledgeModule  # noqa: E402

SERVICE_NAMES = SERVICE_IDS

__all__ = [
    "__version__",
    "SERVICE_IDS", "SERVICE_NAMES", "MemoryKnowledgeModule",
    # errors
    "MemoryError", "MemoryDependencyError", "EntityError",
    "EntityNotFoundError", "EntityValidationError",
    "EntityAmbiguityError", "EntityMergeError", "FactError",
    "FactNotFoundError", "FactValidationError", "FactStateError",
    "RelationshipError", "RelationshipNotFoundError",
    "RelationshipValidationError", "EventMemoryError",
    "EventNotFoundError", "EventValidationError", "IngestionError",
    "IngestionValidationError", "UpdateError", "GraphMemoryError",
    "GraphTraversalMemoryError", "RetrievalError",
    "RetrievalLimitError", "ContextAssemblyError",
    "TemporalMemoryError", "LearningError", "AdmissionRejectedError",
    "RetentionError", "CollectionError", "CollectionNotFoundError",
    "PolicyMemoryError", "MemorySecurityError",
    # types
    "EntityType", "IdentityState", "FactDataType", "KnowledgeStatus",
    "ReviewState", "RelationshipType", "SIGNIFICANT_RELATIONSHIPS",
    "EventCategory", "AnalysisType", "ObservationKind",
    "AdmissionPolicy", "ChangeKind", "ResolutionMethod",
    "ResolutionState", "MergeState", "TemporalMode",
    "RetrievalMethod", "ContextKind", "ContextLabel",
    "RetentionClass", "RetrievalScope",
    "normalize_verification_state",
    # models
    "KnowledgeEntity", "EntityAlias", "ExternalIdentifier",
    "EntityMerge", "KnowledgeFact", "KnowledgeRelationship",
    "KnowledgeEvent", "KnowledgeAnalysis", "KnowledgeObservation",
    "KnowledgeRevision", "KnowledgeSnapshot", "KnowledgeCollection",
    "KnowledgeSourceRef", "KnowledgeEvidenceRef",
    "KnowledgeAssessment", "KnowledgeConflict", "KnowledgeDerivation",
    "KnowledgePolicy", "TaskContext",
    "utcnow_iso", "content_hash", "normalize_name",
    "normalize_token", "normalize_identifier",
    # persistence
    "MemoryStore", "SCHEMAS", "build_match_query",
    # services
    "EntityRegistry", "EntityResolutionService",
    "ResolutionCandidate", "ResolutionResult", "jaccard",
    "token_set", "FactRepository", "RelationshipRepository",
    "EventRepository", "AnalysisRepository",
    "ObservationRepository", "TaskContextRepository",
    "MemoryUpdateEngine", "UpdateDecision", "UpdateResult",
    "KnowledgeIngestionPipeline", "IngestionReport",
    "DEFAULT_ADMISSION_POLICIES", "KnowledgeGraph",
    "MemoryRetrievalService", "RetrievalItem", "RetrievalResult",
    "SemanticSearchService", "ContextAssemblyService",
    "ContextBundle", "ContextItem", "label_for",
    "TemporalMemoryService", "MemoryLearningService",
    "AdmissionOutcome", "AdmissionPolicy",
    "LearningPattern", "MemoryLearningService",
    "RetentionService", "CleanupReport",
    "DEFAULT_RETENTION", "CollectionService", "MemoryMonitor",
    "MemoryAuditService",
]
