"""Evidence audit trail — delegates to the existing ``omar_data``
``ProvenanceStore.audit`` (no competing audit implementation).

Actions are recorded in the shared audit log under the ``evidence``
namespace with correlation ids; the service degrades to a no-op with
an explicit ``available=False`` flag when the data module is absent.
"""

from __future__ import annotations

from typing import Any, Mapping

from .errors import EvidenceDependencyError

__all__ = ["EvidenceAuditService"]


class EvidenceAuditService:
    """Thin, honest wrapper over ``data.provenance`` audit APIs."""

    def __init__(self, provenance: Any | None = None,
                 *, namespace: str = "evidence") -> None:
        self._provenance = provenance
        self._namespace = namespace

    @property
    def available(self) -> bool:
        return self._provenance is not None

    def record(
        self,
        action: str,
        *,
        entity_type: str = "",
        entity_id: str = "",
        actor: str = "evidence.truth",
        details: Mapping[str, Any] | None = None,
        correlation_id: str = "",
    ) -> Any:
        """Append one audit event (redacted details, correlation id)."""
        if not action:
            raise EvidenceDependencyError(
                "audit action is required")
        if self._provenance is None:
            return None  # honest no-op — callers check .available
        from .security import redact_secrets
        safe_details = dict(details or {})
        for key in list(safe_details):
            val = safe_details[key]
            if isinstance(val, str):
                safe_details[key] = redact_secrets(val)[:2000]
        return self._provenance.audit(
            action,
            namespace=self._namespace,
            entity_type=entity_type,
            entity_id=entity_id,
            actor=actor,
            details=safe_details,
            correlation_id=correlation_id,
        )

    def events(self, *, action: str | None = None,
               limit: int = 100) -> list[Any]:
        if self._provenance is None:
            return []
        return self._provenance.audit_events(
            namespace=self._namespace, action=action, limit=limit)

    def require(self) -> Any:
        if self._provenance is None:
            raise EvidenceDependencyError(
                "evidence audit backend unavailable "
                "(data.provenance not registered)")
        return self._provenance
