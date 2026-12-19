"""omar_evidence — Evidence & Truth Infrastructure (Phase 1.5).

Transforms raw acquired information into traceable, verifiable,
time-aware, evidence-backed claims:

* :class:`EvidenceTruthModule` — CoreEngine module (``evidence.*``
  services, ``evidence.*``/``claim.*``/``conflict.*`` events);
* :class:`EvidenceRegistry` / :class:`ClaimRegistry` — typed records
  with idempotent writes and append-only history;
* :class:`ClaimVerifier` — deterministic 18-step verification
  (a model can never verify itself);
* :class:`SourceRegistry` + reliability/dependency intelligence —
  shared upstreams are never counted as independence;
* :class:`ConflictDetector` / :class:`ConflictResolver` —
  comparability-first conflicts with preserved history;
* :class:`TemporalEvidenceService` — as-of queries, snapshots,
  revision chains, no look-ahead;
* :class:`EvidenceGraph` — bounded persistent relationship graph;
* :class:`ConfidenceAssessmentService` — explainable dimensions;
* persistence exclusively via ``omar_data`` repositories.

Everything is offline-testable; no network or AI is required for
deterministic verification.
"""

from __future__ import annotations

from .ai_bridge import AiEvidenceBridge, ExtractionResult, validate_extraction
from .audit import EvidenceAuditService
from .claims import ClaimRegistry, check_transition
from .confidence import ConfidenceAssessment, ConfidenceAssessmentService
from .conflicts import DOCUMENTED_RULES, ConflictDetector, ConflictResolver
from .domain import (
    ComparabilityResult,
    DomainValidator,
    DomainValidatorRegistry,
    default_validators,
)
from .errors import (
    ClaimNotFoundError,
    ClaimTransitionError,
    ClaimValidationError,
    ConflictNotFoundError,
    ConflictStateError,
    EvidenceDependencyError,
    EvidenceError,
    EvidenceIntegrityError,
    EvidenceNotFoundError,
    EvidenceTooLargeError,
    EvidenceUnsafeContentError,
    EvidenceValidationError,
    GraphError,
    GraphTraversalError,
    PolicyNotFoundError,
    PolicyError,
    SourceNotFoundError,
    SourceValidationError,
    TemporalError,
    VerificationError,
)
from .evidence import EvidenceRegistry
from .graph import EvidenceGraph
from .module import SERVICE_IDS, EvidenceTruthModule
from .monitor import EvidenceMonitor
from .models import (
    ClaimRecord,
    ConflictRecord,
    EvidenceEdge,
    EvidenceRecord,
    SourceProfile,
    VerificationAssessment,
)
from .policy import (
    ConfidencePolicy,
    EvidencePolicy,
    EvidencePolicyRegistry,
    VerificationPolicy,
)
from .reporting import VerificationReport, report_from_assessment
from .security import (
    guard_payload,
    redact_secrets,
    validate_source_ref,
    wrap_untrusted,
)
from .sources import (
    ReliabilityReport,
    SourceDependencyService,
    SourceRegistry,
    SourceReliabilityService,
)
from .store import EvidenceStore, SCHEMAS
from .temporal import TemporalEvidenceService
from .types import (
    ClaimCategory,
    ConflictCategory,
    ConflictSeverity,
    ConflictState,
    ContentClass,
    DerivationMethod,
    EvidenceQueryMode,
    EvidenceType,
    IndependenceState,
    IntegrityStatus,
    RelationshipType,
    ReliabilityDimension,
    ReliabilityKind,
    SourceType,
    VerificationStatus,
)
from .verification import ClaimVerifier

__version__ = "1.5.0"

__all__ = [
    "__version__",
    # module + services
    "EvidenceTruthModule",
    "SERVICE_IDS",
    # registries / engines
    "EvidenceRegistry",
    "ClaimRegistry",
    "ClaimVerifier",
    "SourceRegistry",
    "SourceReliabilityService",
    "SourceDependencyService",
    "ConflictDetector",
    "ConflictResolver",
    "EvidenceGraph",
    "TemporalEvidenceService",
    "ConfidenceAssessmentService",
    "ConfidenceAssessment",
    "EvidencePolicyRegistry",
    "EvidenceAuditService",
    "EvidenceMonitor",
    "AiEvidenceBridge",
    "ExtractionResult",
    "validate_extraction",
    # models
    "EvidenceRecord",
    "ClaimRecord",
    "SourceProfile",
    "ConflictRecord",
    "VerificationAssessment",
    "EvidenceEdge",
    "VerificationReport",
    "report_from_assessment",
    "ReliabilityReport",
    "ComparabilityResult",
    "DomainValidator",
    "DomainValidatorRegistry",
    "default_validators",
    # policies
    "ConfidencePolicy",
    "VerificationPolicy",
    "EvidencePolicy",
    # store
    "EvidenceStore",
    "SCHEMAS",
    "check_transition",
    "DOCUMENTED_RULES",
    # security helpers
    "guard_payload",
    "redact_secrets",
    "validate_source_ref",
    "wrap_untrusted",
    # types
    "EvidenceType",
    "ClaimCategory",
    "VerificationStatus",
    "ConflictState",
    "ConflictCategory",
    "ConflictSeverity",
    "RelationshipType",
    "ReliabilityDimension",
    "ReliabilityKind",
    "IndependenceState",
    "SourceType",
    "ContentClass",
    "IntegrityStatus",
    "DerivationMethod",
    "EvidenceQueryMode",
    # errors
    "EvidenceError",
    "EvidenceValidationError",
    "EvidenceNotFoundError",
    "EvidenceIntegrityError",
    "EvidenceTooLargeError",
    "EvidenceUnsafeContentError",
    "EvidenceDependencyError",
    "ClaimValidationError",
    "ClaimNotFoundError",
    "ClaimTransitionError",
    "SourceNotFoundError",
    "SourceValidationError",
    "PolicyError",
    "VerificationError",
    "ConflictNotFoundError",
    "ConflictStateError",
    "GraphError",
    "GraphTraversalError",
    "TemporalError",
    "PolicyNotFoundError",
]
