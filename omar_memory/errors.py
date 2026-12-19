"""Memory & Knowledge error hierarchy (Phase 1.6).

Every error carries a stable ``code`` and optional ``context`` dict,
mirroring the Phase 1.4/1.5 error conventions (``OmarError``
subclasses with class-level ``code``).
"""

from __future__ import annotations

from typing import Any, Mapping

from omar_core.errors import OmarError


class MemoryError(OmarError):
    """Base error for the memory & knowledge subsystem."""

    code = "MEMORY_ERROR"


class MemoryDependencyError(MemoryError):
    """A required module/service is unavailable."""

    code = "MEMORY_DEPENDENCY"


class EntityError(MemoryError):
    """Base for entity registry problems."""

    code = "ENTITY_ERROR"


class EntityNotFoundError(EntityError):
    code = "ENTITY_NOT_FOUND"


class EntityValidationError(EntityError):
    code = "ENTITY_INVALID"


class EntityAmbiguityError(EntityError):
    """Resolution produced multiple plausible candidates."""

    code = "ENTITY_AMBIGUOUS"


class MergeError(EntityError):
    """Illegal or refused entity merge."""

    code = "ENTITY_MERGE_ERROR"


#: friendlier alias used in the public API
EntityMergeError = MergeError


class FactError(MemoryError):
    """Base for fact problems."""

    code = "FACT_ERROR"


class FactNotFoundError(FactError):
    code = "FACT_NOT_FOUND"


class FactValidationError(FactError):
    code = "FACT_INVALID"


class FactStateError(FactError):
    """Illegal fact transition (e.g. revising a superseded fact)."""

    code = "FACT_STATE"


class RelationshipError(MemoryError):
    code = "RELATIONSHIP_ERROR"


class RelationshipNotFoundError(RelationshipError):
    code = "RELATIONSHIP_NOT_FOUND"


class RelationshipValidationError(RelationshipError):
    code = "RELATIONSHIP_INVALID"


class EventMemoryError(MemoryError):
    code = "EVENT_ERROR"


class EventNotFoundError(EventMemoryError):
    code = "EVENT_NOT_FOUND"


class EventValidationError(EventMemoryError):
    code = "EVENT_INVALID"


class IngestionError(MemoryError):
    code = "INGESTION_ERROR"


class IngestionValidationError(IngestionError):
    """The whole batch failed schema validation (nothing accepted)."""

    code = "INGESTION_INVALID"


class UpdateError(MemoryError):
    code = "UPDATE_ERROR"


class GraphMemoryError(MemoryError):
    """Knowledge graph problems (alias of GraphError semantics)."""

    code = "MEMORY_GRAPH_ERROR"


class GraphTraversalMemoryError(GraphMemoryError):
    code = "MEMORY_GRAPH_TRAVERSAL"


class RetrievalError(MemoryError):
    code = "RETRIEVAL_ERROR"


class RetrievalLimitError(RetrievalError):
    """Query exceeded a configured bound."""

    code = "RETRIEVAL_LIMIT"


class ContextAssemblyError(MemoryError):
    code = "CONTEXT_ERROR"


class TemporalMemoryError(MemoryError):
    code = "TEMPORAL_ERROR"


class LearningError(MemoryError):
    code = "LEARNING_ERROR"


class AdmissionRejectedError(LearningError):
    """Admission policy rejected the candidate."""

    code = "ADMISSION_REJECTED"


class RetentionError(MemoryError):
    code = "RETENTION_ERROR"


class CollectionError(MemoryError):
    code = "COLLECTION_ERROR"


class CollectionNotFoundError(CollectionError):
    code = "COLLECTION_NOT_FOUND"


class PolicyMemoryError(MemoryError):
    code = "MEMORY_POLICY_ERROR"


class MemorySecurityError(MemoryError):
    """Untrusted/unsafe content refused by memory guards."""

    code = "MEMORY_SECURITY"
