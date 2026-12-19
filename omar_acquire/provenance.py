"""Provenance attachment via the EXISTING omar_data ProvenanceStore.

This is a thin adapter — no competing provenance implementation.
Every acquired record can answer: which provider, which source ref,
when retrieved, when the original data was timestamped, which content
hash/quality status, and which version an analysis used.
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, Mapping

from omar_data import ProvenanceStore

from .errors import AcquisitionDependencyError
from .quality import content_hash
from .types import DataCategory, QualityStatus, SourceMeta


class ProvenanceAttacher:
    """Writes acquisition versions + audit events through omar_data."""

    def __init__(
        self,
        store: ProvenanceStore,
        *,
        emit: Any = None,
    ) -> None:
        if store is None:
            raise AcquisitionDependencyError(
                "ProvenanceStore required (omar_data integration missing)"
            )
        self._store = store
        self._lock = threading.RLock()

    @property
    def inner(self) -> ProvenanceStore:
        return self._store

    def attach(
        self,
        *,
        category: DataCategory,
        record_key: str,
        payload: Mapping[str, Any],
        source: SourceMeta,
        quality: QualityStatus,
        instrument_id: str = "",
        occurred_at: datetime | None = None,
        change_summary: str = "",
    ) -> dict[str, Any]:
        """Record one acquired record as a versioned entity.

        Entity identity: ``acq:<category>:<record_key>`` — re-acquiring
        identical content does not create a phantom version (content
        hash unchanged); changed content becomes a new version with
        full lineage.
        """
        version_payload = {
            "payload": _jsonable(payload),
            "provider_id": source.provider_id,
            "source_ref": source.source_ref,
            "retrieved_at": source.retrieved_at,
            "original_timestamp": source.original_timestamp,
            "data_latency": source.data_latency.value,
            "quality": quality.value,
            "content_hash": content_hash(payload),
            "instrument_id": instrument_id,
        }
        with self._lock:
            rec = self._store.record(
                f"acq:{category.value}",
                record_key,
                version_payload,
                namespace="acquisition",
                source=source.provider_id,
                occurred_at=(
                    occurred_at.isoformat() if occurred_at
                    else source.original_timestamp or None
                ),
                actor=f"provider:{source.provider_id}",
                change_summary=change_summary
                or f"acquired via {source.provider_id}",
            )
        return {
            "entity_type": f"acq:{category.value}",
            "entity_id": record_key,
            "version": rec.version,
            "payload_hash": rec.payload_hash,
        }

    def audit(
        self,
        action: str,
        *,
        details: Mapping[str, Any],
        correlation_id: str = "",
    ) -> None:
        with self._lock:
            self._store.audit(
                action,
                namespace="acquisition",
                entity_type="acquisition",
                entity_id=correlation_id or "-",
                actor="acquisition.engine",
                details=dict(details),
                correlation_id=correlation_id,
            )

    def lineage(self, category: DataCategory, record_key: str) -> list[Any]:
        with self._lock:
            return self._store.lineage(
                f"acq:{category.value}", record_key,
                namespace="acquisition",
            )

    def which_version_used(
        self, category: DataCategory, record_key: str, version: int
    ) -> dict[str, Any]:
        """Answer: 'which source/data version supported my analysis?'"""
        with self._lock:
            rec = self._store.get_version(
                f"acq:{category.value}", record_key, version,
                namespace="acquisition",
            )
        return {
            "entity_type": rec.entity_type,
            "entity_id": rec.entity_id,
            "version": rec.version,
            "source": rec.source,
            "recorded_at": rec.recorded_at,
            "occurred_at": rec.occurred_at,
            "payload_hash": rec.payload_hash,
            "payload": rec.payload,
        }


def _jsonable(payload: Mapping[str, Any]) -> dict[str, Any]:
    from .store import dumps
    import json

    return json.loads(dumps(payload))


__all__ = ["ProvenanceAttacher"]
