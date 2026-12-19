"""Persistence for acquired data through the EXISTING Data
Infrastructure (omar_data) — no competing storage implementation.

Schemas are registered on the data module's SchemaRegistry; writes go
through Repository/DatabaseEngine; provenance flows through
``ProvenanceStore.record``; caching flows through ``DataCache``.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from decimal import Decimal
from typing import Any, Mapping, Sequence

from omar_data import (
    ColumnDef,
    DataError,
    FilterSpec,
    IndexDef,
    PageRequest,
    Repository,
    SortSpec,
    TableSchema,
)

from .errors import AcquisitionDependencyError
from .quality import content_hash
from .types import DataCategory, JobStatus, QualityStatus

# ------------------------------------------------------------------ schemas

PRICES_SCHEMA = TableSchema(
    name="acq_prices",
    columns=(
        ColumnDef("id", "TEXT", primary_key=True),
        ColumnDef("namespace", "TEXT", nullable=False),
        ColumnDef("instrument_id", "TEXT", nullable=False),
        ColumnDef("interval", "TEXT", nullable=False),
        ColumnDef("ts", "TEXT", nullable=False),
        ColumnDef("open", "TEXT"),
        ColumnDef("high", "TEXT"),
        ColumnDef("low", "TEXT"),
        ColumnDef("close", "TEXT", nullable=False),
        ColumnDef("volume", "TEXT"),
        ColumnDef("currency", "TEXT"),
        ColumnDef("provider_id", "TEXT", nullable=False),
        ColumnDef("adjusted", "INTEGER"),
        ColumnDef("quality", "TEXT", nullable=False),
        ColumnDef("content_hash", "TEXT", nullable=False),
        ColumnDef("created_at", "TEXT", nullable=False),
    ),
    indexes=(
        IndexDef(("instrument_id", "interval", "ts")),
        IndexDef(("content_hash",)),
    ),
    namespace_column="namespace",
)

RECORDS_SCHEMA = TableSchema(
    name="acq_records",
    columns=(
        ColumnDef("id", "TEXT", primary_key=True),
        ColumnDef("namespace", "TEXT", nullable=False),
        ColumnDef("category", "TEXT", nullable=False),
        ColumnDef("record_key", "TEXT", nullable=False),
        ColumnDef("entity_id", "TEXT", nullable=False),
        ColumnDef("payload", "TEXT", nullable=False),
        ColumnDef("provider_id", "TEXT", nullable=False),
        ColumnDef("source_ref", "TEXT"),
        ColumnDef("original_timestamp", "TEXT"),
        ColumnDef("retrieved_at", "TEXT", nullable=False),
        ColumnDef("quality", "TEXT", nullable=False),
        ColumnDef("content_hash", "TEXT", nullable=False),
        ColumnDef("created_at", "TEXT", nullable=False),
    ),
    indexes=(
        IndexDef(("category", "record_key")),
        IndexDef(("content_hash",)),
    ),
    namespace_column="namespace",
)

JOBS_SCHEMA = TableSchema(
    name="acq_jobs",
    columns=(
        ColumnDef("id", "TEXT", primary_key=True),
        ColumnDef("namespace", "TEXT", nullable=False),
        ColumnDef("status", "TEXT", nullable=False),
        ColumnDef("idempotency_key", "TEXT"),
        ColumnDef("correlation_id", "TEXT", nullable=False),
        ColumnDef("counts", "TEXT", nullable=False),
        ColumnDef("errors", "TEXT"),
        ColumnDef("started_at", "TEXT", nullable=False),
        ColumnDef("finished_at", "TEXT"),
    ),
    indexes=(IndexDef(("idempotency_key",)),),
    namespace_column="namespace",
)

FRESHNESS_SCHEMA = TableSchema(
    name="acq_freshness",
    columns=(
        ColumnDef("id", "TEXT", primary_key=True),
        ColumnDef("namespace", "TEXT", nullable=False),
        ColumnDef("freshness_key", "TEXT", nullable=False),
        ColumnDef("last_success_at", "REAL"),
        ColumnDef("last_attempt_at", "REAL"),
        ColumnDef("last_status", "TEXT"),
        ColumnDef("next_eligible_at", "REAL"),
        ColumnDef("last_record_ts", "REAL"),
        ColumnDef("updated_at", "TEXT", nullable=False),
    ),
    indexes=(IndexDef(("freshness_key",)),),
    namespace_column="namespace",
)

INSTRUMENTS_SCHEMA = TableSchema(
    name="acq_instruments",
    columns=(
        ColumnDef("id", "TEXT", primary_key=True),
        ColumnDef("namespace", "TEXT", nullable=False),
        ColumnDef("instrument_id", "TEXT", nullable=False),
        ColumnDef("symbol", "TEXT", nullable=False),
        ColumnDef("asset_class", "TEXT", nullable=False),
        ColumnDef("exchange", "TEXT"),
        ColumnDef("payload", "TEXT", nullable=False),
        ColumnDef("created_at", "TEXT", nullable=False),
    ),
    indexes=(IndexDef(("instrument_id",)),),
    namespace_column="namespace",
)

ACQUISITION_SCHEMAS: tuple[TableSchema, ...] = (
    PRICES_SCHEMA,
    RECORDS_SCHEMA,
    JOBS_SCHEMA,
    FRESHNESS_SCHEMA,
    INSTRUMENTS_SCHEMA,
)

# ids in these tables are composite-friendly text keys (not FKs)


def _json_default(o: Any) -> Any:
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, (set, frozenset, tuple)):
        return list(o)
    if hasattr(o, "value"):          # enums
        return o.value
    if hasattr(o, "as_dict"):
        return o.as_dict()
    return str(o)


def dumps(payload: Mapping[str, Any]) -> str:
    return json.dumps(payload, default=_json_default, sort_keys=True,
                      ensure_ascii=True)


class AcquisitionStore:
    """Typed persistence facade over omar_data repositories."""

    def __init__(
        self,
        *,
        repositories: Any,          # omar_data RepositoryFactory
        namespace: str = "acquisition",
        database: Any = None,       # DatabaseEngine for raw ops
    ) -> None:
        self._repos = repositories
        self._ns = namespace
        self._db = database
        self._lock = threading.RLock()
        self._schemas_ready = False

    @property
    def namespace(self) -> str:
        return self._ns

    def ensure_schemas(self) -> None:
        """Idempotently create tables (called by the module)."""
        with self._lock:
            if self._schemas_ready:
                return
            for schema in ACQUISITION_SCHEMAS:
                self._repos.create(schema, namespace=self._ns)
            self._schemas_ready = True

    # -- prices ------------------------------------------------------------
    def upsert_price(self, bar: Mapping[str, Any]) -> bool:
        """Insert an OHLCV bar unless identical content exists.

        Returns True when a row was written, False when it was an
        idempotent duplicate.
        """
        self.ensure_schemas()
        chash = content_hash(bar)
        key = (
            f"{bar['instrument_id']}|{bar['interval']}"
            f"|{bar['ts'].isoformat() if hasattr(bar['ts'], 'isoformat') else bar['ts']}"
            f"|{bar['provider_id']}"
        )
        repo = self._repos.create(PRICES_SCHEMA, namespace=self._ns)
        existing = repo.list(
            filters=(FilterSpec("content_hash", "eq", chash),), limit=1
        )
        if existing:
            return False
        # same slot different content -> keep both only if provider
        # differs; same provider+slot -> replace (revision)
        same_slot = repo.list(
            filters=(
                FilterSpec("instrument_id", "eq", bar["instrument_id"]),
                FilterSpec("interval", "eq", bar["interval"]),
                FilterSpec("ts", "eq", _ts_str(bar["ts"])),
                FilterSpec("provider_id", "eq", bar["provider_id"]),
            ),
            limit=2,
        )
        if same_slot:
            repo.delete(same_slot[0]["id"], force=True)
        repo.insert(
            {
                "id": key,
                "instrument_id": bar["instrument_id"],
                "interval": bar["interval"],
                "ts": _ts_str(bar["ts"]),
                "open": _dec(bar.get("open")),
                "high": _dec(bar.get("high")),
                "low": _dec(bar.get("low")),
                "close": _dec(bar["close"]),
                "volume": _dec(bar.get("volume")),
                "currency": bar.get("currency") or "",
                "provider_id": bar["provider_id"],
                "adjusted": (
                    None if bar.get("adjusted") is None
                    else int(bool(bar["adjusted"]))
                ),
                "quality": _q(bar.get("quality")),
                "content_hash": chash,
                "created_at": datetime.utcnow().isoformat(),
            }
        )
        return True

    def list_prices(
        self,
        *,
        instrument_id: str,
        interval: str,
        start: str | None = None,
        end: str | None = None,
        limit: int = 1_000,
    ) -> list[dict[str, Any]]:
        self.ensure_schemas()
        repo = self._repos.create(PRICES_SCHEMA, namespace=self._ns)
        filters = [
            FilterSpec("instrument_id", "eq", instrument_id),
            FilterSpec("interval", "eq", interval),
        ]
        if start:
            filters.append(FilterSpec("ts", "gte", start))
        if end:
            # date-only end must include the whole day (stored ts is
            # full ISO with time+tz; plain string compare would cut it)
            if len(end) == 10:
                end = end + "T23:59:59.999999+00:00"
            filters.append(FilterSpec("ts", "lte", end))
        rows = repo.list(
            filters=tuple(filters),
            sorts=(SortSpec("ts"),),
            limit=min(limit, 1_000),
        )
        return rows

    # -- generic records ---------------------------------------------------
    def save_record(
        self,
        *,
        category: DataCategory,
        record_key: str,
        entity_id: str,
        payload: Mapping[str, Any],
        provider_id: str,
        source_ref: str = "",
        original_timestamp: str = "",
        retrieved_at: str = "",
        quality: QualityStatus = QualityStatus.UNVERIFIED,
    ) -> tuple[bool, str]:
        """Persist a normalized record. Returns (written, content_hash).

        Idempotent: identical content for the same record_key is a
        no-op; different content creates a new current row (history
        lives in omar_data provenance).
        """
        self.ensure_schemas()
        chash = content_hash(payload)
        repo = self._repos.create(RECORDS_SCHEMA, namespace=self._ns)
        existing = repo.list(
            filters=(
                FilterSpec("record_key", "eq", record_key),
                FilterSpec("content_hash", "eq", chash),
            ),
            limit=1,
        )
        if existing:
            return False, chash
        repo.insert(
            {
                "id": f"{category.value}|{record_key}|{chash[:16]}",
                "category": category.value,
                "record_key": record_key,
                "entity_id": entity_id,
                "payload": dumps(payload),
                "provider_id": provider_id,
                "source_ref": source_ref[:500],
                "original_timestamp": original_timestamp[:64],
                "retrieved_at": retrieved_at
                or datetime.utcnow().isoformat(),
                "quality": quality.value,
                "content_hash": chash,
                "created_at": datetime.utcnow().isoformat(),
            }
        )
        return True, chash

    def find_record(
        self, *, record_key: str, content_hash_: str | None = None
    ) -> dict[str, Any] | None:
        self.ensure_schemas()
        repo = self._repos.create(RECORDS_SCHEMA, namespace=self._ns)
        filters = [FilterSpec("record_key", "eq", record_key)]
        if content_hash_:
            filters.append(
                FilterSpec("content_hash", "eq", content_hash_)
            )
        rows = repo.list(filters=tuple(filters), limit=1)
        return rows[0] if rows else None

    def records_by_category(
        self, category: DataCategory, *, limit: int = 500
    ) -> list[dict[str, Any]]:
        self.ensure_schemas()
        repo = self._repos.create(RECORDS_SCHEMA, namespace=self._ns)
        return repo.list(
            filters=(FilterSpec("category", "eq", category.value),),
            sorts=(SortSpec("created_at", descending=True),),
            limit=min(limit, 500),
        )

    # -- job history -------------------------------------------------------
    def record_job(
        self,
        *,
        job_id: str,
        status: JobStatus,
        correlation_id: str,
        counts: Mapping[str, int],
        errors: Sequence[str] = (),
        idempotency_key: str = "",
        started_at: str = "",
        finished_at: str = "",
    ) -> None:
        self.ensure_schemas()
        repo = self._repos.create(JOBS_SCHEMA, namespace=self._ns)
        row = {
            "id": job_id,
            "status": status.value,
            "idempotency_key": idempotency_key or None,
            "correlation_id": correlation_id,
            "counts": dumps(dict(counts)),
            "errors": dumps(list(errors[:50])),
            "started_at": started_at or datetime.utcnow().isoformat(),
            "finished_at": finished_at or None,
        }
        existing = repo.get(job_id)
        if existing:
            repo.update(job_id, {
                "status": status.value,
                "counts": row["counts"],
                "errors": row["errors"],
                "finished_at": row["finished_at"],
            })
        else:
            repo.insert(row)

    def job_history(self, *, limit: int = 50) -> list[dict[str, Any]]:
        self.ensure_schemas()
        repo = self._repos.create(JOBS_SCHEMA, namespace=self._ns)
        return repo.list(
            sorts=(SortSpec("started_at", descending=True),), limit=min(limit, 100)
        )

    def find_job_by_idempotency(self, key: str) -> dict[str, Any] | None:
        if not key:
            return None
        self.ensure_schemas()
        repo = self._repos.create(JOBS_SCHEMA, namespace=self._ns)
        rows = repo.list(
            filters=(FilterSpec("idempotency_key", "eq", key),),
            sorts=(SortSpec("started_at", descending=True),),
            limit=1,
        )
        return rows[0] if rows else None

    # -- freshness persistence --------------------------------------------
    def save_freshness(
        self, freshness_key: str, state: Mapping[str, Any]
    ) -> None:
        self.ensure_schemas()
        repo = self._repos.create(FRESHNESS_SCHEMA, namespace=self._ns)
        row_id = f"{self._ns}|{freshness_key}"
        fields = {
            "freshness_key": freshness_key,
            "last_success_at": state.get("last_success_at"),
            "last_attempt_at": state.get("last_attempt_at"),
            "last_status": state.get("last_status") or "",
            "next_eligible_at": state.get("next_eligible_at"),
            "last_record_ts": state.get("last_record_ts"),
            "updated_at": datetime.utcnow().isoformat(),
        }
        if repo.get(row_id):
            repo.update(row_id, fields)
        else:
            repo.insert({"id": row_id, **fields})

    def load_freshness(self) -> list[dict[str, Any]]:
        self.ensure_schemas()
        repo = self._repos.create(FRESHNESS_SCHEMA, namespace=self._ns)
        return repo.list(limit=100)

    # -- instrument persistence -------------------------------------------
    def save_instrument(self, inst: Any) -> None:
        self.ensure_schemas()
        repo = self._repos.create(INSTRUMENTS_SCHEMA, namespace=self._ns)
        payload = inst.as_dict()
        row_id = f"{self._ns}|{inst.instrument_id}"
        fields = {
            "instrument_id": inst.instrument_id,
            "symbol": inst.symbol,
            "asset_class": inst.asset_class.value,
            "exchange": inst.exchange or "",
            "payload": dumps(payload),
        }
        if repo.get(row_id):
            repo.update(row_id, fields)
        else:
            repo.insert(
                {"id": row_id, "created_at": datetime.utcnow().isoformat(),
                 **fields}
            )

    def load_instruments(self) -> list[dict[str, Any]]:
        self.ensure_schemas()
        repo = self._repos.create(INSTRUMENTS_SCHEMA, namespace=self._ns)
        return repo.list(limit=500)


def _ts_str(ts: Any) -> str:
    if isinstance(ts, datetime):
        return ts.isoformat()
    return str(ts)


def _dec(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, Decimal):
        return str(v)
    return str(v)


def _q(v: Any) -> str:
    if isinstance(v, QualityStatus):
        return v.value
    return str(v or QualityStatus.UNVERIFIED.value)


__all__ = [
    "AcquisitionStore",
    "ACQUISITION_SCHEMAS",
    "PRICES_SCHEMA",
    "RECORDS_SCHEMA",
    "JOBS_SCHEMA",
    "FRESHNESS_SCHEMA",
    "INSTRUMENTS_SCHEMA",
]
