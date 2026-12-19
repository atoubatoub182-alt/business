"""Memory audit — delegates to ``omar_data`` provenance (one audit
log for the platform), with secret redaction on details."""

from __future__ import annotations

from typing import Any, Mapping

from omar_evidence.security import redact_secrets


class MemoryAuditService:
    """Namespace ``memory`` audit records via ``data.provenance``."""

    def __init__(self, provenance: Any | None) -> None:
        self._provenance = provenance

    @property
    def available(self) -> bool:
        return self._provenance is not None

    def record(self, action: str, *, entity_type: str,
               entity_id: str,
               details: Mapping[str, Any] | None = None,
               actor: str = "system",
               change_summary: str | None = None) -> bool:
        """Write an audit record (redacted). Returns False honestly
        when the provenance backend is unavailable."""
        if self._provenance is None:
            return False
        safe = {k: redact_secrets(str(v))[:500]
                for k, v in dict(details or {}).items()}
        try:
            self._provenance.record(
                entity_type, entity_id, safe,
                namespace="memory", source="memory.knowledge",
                actor=actor,
                change_summary=(change_summary or action)[:500])
            return True
        except Exception:  # noqa: BLE001 — audit must not break writes
            return False

    def audit_action(self, action: str, *, entity_type: str,
                     entity_id: str,
                     details: Mapping[str, Any] | None = None,
                     actor: str = "system") -> bool:
        """Free-form audit action (append)."""
        if self._provenance is None:
            return False
        safe = {k: redact_secrets(str(v))[:500]
                for k, v in dict(details or {}).items()}
        try:
            self._provenance.audit(
                action, entity_type=entity_type,
                entity_id=entity_id, details=safe,
                namespace="memory", actor=actor)
            return True
        except Exception:  # noqa: BLE001
            return False
