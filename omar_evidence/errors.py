"""Typed error hierarchy for the Evidence & Truth Infrastructure.

Every failure that crosses a subsystem boundary is normalized into one
of these errors so callers never interpret storage/SQL/details.
"""

from __future__ import annotations

from typing import Any

from omar_core.errors import OmarError


class EvidenceError(OmarError):
    """Base class for all evidence & truth errors."""

    code = "EVIDENCE_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, context=context)
        if code:
            self.code = code


# -- model / validation -----------------------------------------------------

class EvidenceValidationError(EvidenceError):
    code = "EVIDENCE_VALIDATION_FAILED"


class EvidenceIntegrityError(EvidenceError):
    """Stored content does not match its recorded hash."""

    code = "EVIDENCE_INTEGRITY"


class EvidenceNotFoundError(EvidenceError):
    code = "EVIDENCE_NOT_FOUND"


class ClaimValidationError(EvidenceError):
    code = "CLAIM_VALIDATION_FAILED"


class ClaimTransitionError(EvidenceError):
    """Requested claim status transition is not allowed."""

    code = "CLAIM_TRANSITION_INVALID"


class ClaimNotFoundError(EvidenceError):
    code = "CLAIM_NOT_FOUND"


# -- sources ----------------------------------------------------------------

class SourceNotFoundError(EvidenceError):
    code = "SOURCE_NOT_FOUND"


class SourceValidationError(EvidenceError):
    code = "SOURCE_VALIDATION_FAILED"


# -- verification / conflicts ----------------------------------------------

class VerificationError(EvidenceError):
    code = "VERIFICATION_FAILED"


class ConflictNotFoundError(EvidenceError):
    code = "CONFLICT_NOT_FOUND"


class ConflictStateError(EvidenceError):
    """Illegal conflict lifecycle transition or resolution attempt."""

    code = "CONFLICT_STATE_INVALID"


# -- graph / temporal / policy ----------------------------------------------

class GraphError(EvidenceError):
    code = "GRAPH_ERROR"


class GraphTraversalError(GraphError):
    """Depth/limit/cycle contract violated by a traversal request."""

    code = "GRAPH_TRAVERSAL"


class TemporalError(EvidenceError):
    code = "TEMPORAL_ERROR"


class PolicyError(EvidenceError):
    code = "POLICY_ERROR"


class PolicyNotFoundError(PolicyError):
    code = "POLICY_NOT_FOUND"


# -- integration / security --------------------------------------------------

class EvidenceDependencyError(EvidenceError):
    """Required backing service (omar_data) is unavailable."""

    code = "EVIDENCE_DEPENDENCY_MISSING"


class EvidenceUnsafeContentError(EvidenceError):
    """Untrusted content rejected by a security control."""

    code = "EVIDENCE_UNSAFE_CONTENT"


class EvidenceTooLargeError(EvidenceError):
    """Payload/document exceeds the configured hard limit."""

    code = "EVIDENCE_TOO_LARGE"
