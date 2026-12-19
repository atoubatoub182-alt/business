"""Data versioning & provenance: history, lineage, immutable audit.

Separates three clocks that financial data must never conflate:

* ``occurred_at``  — when the real-world event happened (event time)
* ``recorded_at``  — when the row was written (ingestion time)
* ``version``      — monotonic revision of the content itself

Every version row stores a content hash + source attribution, so
"which version did analysis X use?" and "did the content change?" are
answerable. Audit events are append-only (no update/delete API).
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from .database import DatabaseEngine
from .errors import DataNotFoundError, DataValidationError, SchemaError
from .schema import json_safe
from .types import validate_namespace

__all__ = [
    "VersionRecord",
    "AuditEvent",
    "ProvenanceStore",
    "content_hash",
    "utcnow_iso",
]

_HISTORY_TABLE = "_data_version_history"
_AUDIT_TABLE = "_data_audit_log"


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def content_hash(payload: Mapping[str, Any]) -> str:
    """Canonical SHA-256 over sorted JSON (stable across runs)."""
    blob = json.dumps(
        json_safe(dict(payload)), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class VersionRecord:
    """One immutable revision of one entity."""

    entity_type: str
    entity_id: str
    namespace: str
    version: int
    payload_hash: str
    source: str
    occurred_at: str | None
    recorded_at: str
    actor: str = ""
    parent_hash: str | None = None
    change_summary: str = ""
    payload: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self, *, include_payload: bool = True) -> dict[str, Any]:
        out: dict[str, Any] = {
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "namespace": self.namespace,
            "version": self.version,
            "payload_hash": self.payload_hash,
            "source": self.source,
            "occurred_at": self.occurred_at,
            "recorded_at": self.recorded_at,
            "actor": self.actor,
            "parent_hash": self.parent_hash,
            "change_summary": self.change_summary,
        }
        if include_payload:
            out["payload"] = dict(self.payload)
        return out


@dataclass(frozen=True)
class AuditEvent:
    """Append-only audit entry (immutable once written)."""

    seq: int
    namespace: str
    action: str
    entity_type: str
    entity_id: str
    actor: str
    recorded_at: str
    details: Mapping[str, Any] = field(default_factory=dict)
    correlation_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "namespace": self.namespace,
            "action": self.action,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "actor": self.actor,
            "recorded_at": self.recorded_at,
            "details": dict(self.details),
            "correlation_id": self.correlation_id,
        }


class ProvenanceStore:
    """Version history + lineage + audit log over one engine."""

    def __init__(
        self,
        engine: DatabaseEngine,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._engine = engine
        self._raw_emit = emit
        self._emit = self._safe_emit if emit else None
        self._lock = threading.RLock()
        self._ensure_tables()

    def _safe_emit(
        self, event: str, payload: Mapping[str, Any]
    ) -> None:
        """Redact before ANY payload leaves this store.

        Defense in depth: even if a caller wires a raw emit callback,
        secrets in audit/version details never reach the bus.
        """
        from .security import redact_payload

        assert self._raw_emit is not None
        self._raw_emit(event, redact_payload(dict(payload)))

    def _ensure_tables(self) -> None:
        self._engine.execute(
            f"CREATE TABLE IF NOT EXISTS {_HISTORY_TABLE} ("
            " namespace TEXT NOT NULL,"
            " entity_type TEXT NOT NULL,"
            " entity_id TEXT NOT NULL,"
            " version INTEGER NOT NULL,"
            " payload_hash TEXT NOT NULL,"
            " parent_hash TEXT,"
            " source TEXT NOT NULL,"
            " occurred_at TEXT,"
            " recorded_at TEXT NOT NULL,"
            " actor TEXT NOT NULL DEFAULT '',"
            " change_summary TEXT NOT NULL DEFAULT '',"
            " payload TEXT NOT NULL,"
            " PRIMARY KEY (namespace, entity_type, entity_id, version)"
            ")"
        )
        self._engine.execute(
            f"CREATE TABLE IF NOT EXISTS {_AUDIT_TABLE} ("
            " seq INTEGER PRIMARY KEY AUTOINCREMENT,"
            " namespace TEXT NOT NULL,"
            " action TEXT NOT NULL,"
            " entity_type TEXT NOT NULL DEFAULT '',"
            " entity_id TEXT NOT NULL DEFAULT '',"
            " actor TEXT NOT NULL DEFAULT '',"
            " recorded_at TEXT NOT NULL,"
            " details TEXT NOT NULL DEFAULT '{}',"
            " correlation_id TEXT NOT NULL DEFAULT ''"
            ")"
        )
        # Immutability guard for the audit log: no UPDATE/DELETE ever.
        # (SQLite triggers — a real enforcement, not a convention.)
        self._engine.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{_AUDIT_TABLE}_no_upd "
            f"BEFORE UPDATE ON {_AUDIT_TABLE} "
            "BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END"
        )
        self._engine.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{_AUDIT_TABLE}_no_del "
            f"BEFORE DELETE ON {_AUDIT_TABLE} "
            "BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END"
        )

    # -- versioning -------------------------------------------------------
    def record(
        self,
        entity_type: str,
        entity_id: str,
        payload: Mapping[str, Any],
        *,
        namespace: str = "default",
        source: str = "unknown",
        occurred_at: str | None = None,
        actor: str = "",
        change_summary: str = "",
    ) -> VersionRecord:
        """Append a new version (skips if content hash unchanged)."""
        validate_namespace(namespace)
        if not entity_type or not entity_id:
            raise DataValidationError(
                "entity_type and entity_id are required",
                context={"entity_type": repr(entity_type),
                         "entity_id": repr(entity_id)},
            )
        if occurred_at is not None:
            _validate_iso8601(occurred_at, field_name="occurred_at")

        with self._lock:
            latest = self.latest(entity_type, entity_id, namespace=namespace)
            h = content_hash(payload)
            if latest is not None and latest.payload_hash == h:
                return latest  # no change — do not create a phantom version
            version = (latest.version + 1) if latest else 1
            recorded = utcnow_iso()
            rec = VersionRecord(
                entity_type=entity_type,
                entity_id=entity_id,
                namespace=namespace,
                version=version,
                payload_hash=h,
                source=source,
                occurred_at=occurred_at,
                recorded_at=recorded,
                actor=actor,
                parent_hash=latest.payload_hash if latest else None,
                change_summary=change_summary,
                payload=dict(payload),
            )
            self._engine.execute(
                f"INSERT INTO {_HISTORY_TABLE} "
                "(namespace, entity_type, entity_id, version, "
                " payload_hash, parent_hash, source, occurred_at, "
                " recorded_at, actor, change_summary, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    namespace, entity_type, entity_id, version, h,
                    rec.parent_hash, source, occurred_at, recorded,
                    actor, change_summary,
                    json.dumps(json_safe(dict(payload)), sort_keys=True),
                ),
            )
        if self._emit:
            self._emit(
                "data.version.recorded",
                {
                    "namespace": namespace,
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "version": version,
                    "source": source,
                },
            )
        return rec

    @staticmethod
    def _row_to_version(row: Mapping[str, Any]) -> VersionRecord:
        return VersionRecord(
            entity_type=str(row["entity_type"]),
            entity_id=str(row["entity_id"]),
            namespace=str(row["namespace"]),
            version=int(row["version"]),
            payload_hash=str(row["payload_hash"]),
            source=str(row["source"]),
            occurred_at=row["occurred_at"],
            recorded_at=str(row["recorded_at"]),
            actor=str(row.get("actor", "")),
            parent_hash=row["parent_hash"],
            change_summary=str(row.get("change_summary", "")),
            payload=json.loads(row["payload"] or "{}"),
        )

    def latest(
        self, entity_type: str, entity_id: str, *, namespace: str = "default"
    ) -> VersionRecord | None:
        row = self._engine.query_one(
            f"SELECT * FROM {_HISTORY_TABLE} "
            "WHERE namespace = ? AND entity_type = ? AND entity_id = ? "
            "ORDER BY version DESC LIMIT 1",
            (namespace, entity_type, entity_id),
        )
        return self._row_to_version(row) if row else None

    def get_version(
        self,
        entity_type: str,
        entity_id: str,
        version: int,
        *,
        namespace: str = "default",
    ) -> VersionRecord:
        row = self._engine.query_one(
            f"SELECT * FROM {_HISTORY_TABLE} "
            "WHERE namespace = ? AND entity_type = ? AND entity_id = ? "
            "AND version = ?",
            (namespace, entity_type, entity_id, version),
        )
        if row is None:
            raise DataNotFoundError(
                f"version {version} of {entity_type}/{entity_id} "
                "not found",
                context={"namespace": namespace, "entity_type":
                         entity_type, "entity_id": entity_id,
                         "version": version},
            )
        return self._row_to_version(row)

    def history(
        self, entity_type: str, entity_id: str, *,
        namespace: str = "default", limit: int = 100,
    ) -> list[VersionRecord]:
        rows = self._engine.query(
            f"SELECT * FROM {_HISTORY_TABLE} "
            "WHERE namespace = ? AND entity_type = ? AND entity_id = ? "
            "ORDER BY version DESC LIMIT ?",
            (namespace, entity_type, entity_id, limit),
        )
        return [self._row_to_version(r) for r in rows]

    def lineage(
        self, entity_type: str, entity_id: str, *,
        namespace: str = "default",
    ) -> list[VersionRecord]:
        """Full chain oldest->newest, verifying parent-hash links."""
        chain = list(
            reversed(
                self.history(entity_type, entity_id, namespace=namespace,
                             limit=10_000)
            )
        )
        for prev, curr in zip(chain, chain[1:]):
            if curr.parent_hash != prev.payload_hash:
                raise SchemaError(
                    "lineage broken: parent hash mismatch",
                    code="LINEAGE_BROKEN",
                    context={"entity_type": entity_type,
                             "entity_id": entity_id,
                             "at_version": curr.version},
                )
        return chain

    def changed_between(
        self, entity_type: str, entity_id: str, v1: int, v2: int, *,
        namespace: str = "default",
    ) -> bool:
        a = self.get_version(entity_type, entity_id, v1, namespace=namespace)
        b = self.get_version(entity_type, entity_id, v2, namespace=namespace)
        return a.payload_hash != b.payload_hash

    def entities(
        self, entity_type: str, *, namespace: str = "default"
    ) -> list[str]:
        rows = self._engine.query(
            f"SELECT DISTINCT entity_id FROM {_HISTORY_TABLE} "
            "WHERE namespace = ? AND entity_type = ? ORDER BY entity_id",
            (namespace, entity_type),
        )
        return [str(r["entity_id"]) for r in rows]

    # -- snapshot ---------------------------------------------------------
    def snapshot(
        self, *, namespace: str = "default",
        entity_type: str | None = None,
    ) -> dict[str, Any]:
        """Reproducible snapshot: latest versions, sorted, hashed."""
        sql = (
            "SELECT * FROM {_HISTORY_TABLE} WHERE namespace = ? AND "
            "version = (SELECT MAX(version) FROM {_HISTORY_TABLE} h2 "
            " WHERE h2.namespace = {_HISTORY_TABLE}.namespace "
            " AND h2.entity_type = {_HISTORY_TABLE}.entity_type "
            " AND h2.entity_id = {_HISTORY_TABLE}.entity_id)"
        ).replace("{_HISTORY_TABLE}", _HISTORY_TABLE)
        params: list[Any] = [namespace]
        if entity_type:
            sql += " AND entity_type = ?"
            params.append(entity_type)
        sql += " ORDER BY entity_type, entity_id"
        rows = self._engine.query(sql, params)
        records = [self._row_to_version(r).as_dict(include_payload=True)
                   for r in rows]
        blob = json.dumps(records, sort_keys=True).encode("utf-8")
        return {
            "namespace": namespace,
            "entity_type": entity_type,
            "count": len(records),
            "records": records,
            "snapshot_sha256": hashlib.sha256(blob).hexdigest(),
            "generated_at": utcnow_iso(),
        }

    # -- audit (append-only) ----------------------------------------------
    def audit(
        self,
        action: str,
        *,
        namespace: str = "default",
        entity_type: str = "",
        entity_id: str = "",
        actor: str = "",
        details: Mapping[str, Any] | None = None,
        correlation_id: str = "",
    ) -> AuditEvent:
        validate_namespace(namespace)
        if not action:
            raise DataValidationError("audit action is required")
        recorded = utcnow_iso()
        with self._lock:
            cur = self._engine.execute(
                f"INSERT INTO {_AUDIT_TABLE} "
                "(namespace, action, entity_type, entity_id, actor, "
                " recorded_at, details, correlation_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    namespace, action, entity_type, entity_id, actor,
                    recorded,
                    json.dumps(json_safe(dict(details or {})),
                               sort_keys=True),
                    correlation_id,
                ),
            )
            seq = int(cur.lastrowid or 0)
        ev = AuditEvent(
            seq=seq, namespace=namespace, action=action,
            entity_type=entity_type, entity_id=entity_id, actor=actor,
            recorded_at=recorded, details=dict(details or {}),
            correlation_id=correlation_id,
        )
        if self._emit:
            self._emit("data.audit.recorded", ev.as_dict())
        return ev

    def audit_events(
        self, *, namespace: str | None = None, action: str | None = None,
        limit: int = 100,
    ) -> list[AuditEvent]:
        sql = f"SELECT * FROM {_AUDIT_TABLE} WHERE 1=1"
        params: list[Any] = []
        if namespace is not None:
            validate_namespace(namespace)
            sql += " AND namespace = ?"
            params.append(namespace)
        if action is not None:
            sql += " AND action = ?"
            params.append(action)
        sql += " ORDER BY seq DESC LIMIT ?"
        params.append(limit)
        rows = self._engine.query(sql, params)
        return [
            AuditEvent(
                seq=int(r["seq"]),
                namespace=str(r["namespace"]),
                action=str(r["action"]),
                entity_type=str(r["entity_type"]),
                entity_id=str(r["entity_id"]),
                actor=str(r["actor"]),
                recorded_at=str(r["recorded_at"]),
                details=json.loads(r["details"] or "{}"),
                correlation_id=str(r["correlation_id"]),
            )
            for r in rows
        ]


def _validate_iso8601(value: str, *, field_name: str) -> None:
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise DataValidationError(
            f"{field_name} must be ISO-8601",
            context={field_name: value[:40]},
        ) from None
    if dt.tzinfo is None:
        raise DataValidationError(
            f"{field_name} must be timezone-aware",
            context={field_name: value[:40]},
        )
