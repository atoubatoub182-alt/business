"""Vector storage + semantic retrieval (local, stdlib-only).

* :class:`VectorStore` — the pluggable interface (a future pgvector /
  external engine implements this same contract).
* :class:`SqliteVectorStore` — real local backend persisting vectors
  as BLOBs (float32-packed) in SQLite with namespace isolation,
  dimension validation, batch ops, metadata filtering, cosine / dot
  metrics, top-k retrieval with deterministic tie-breaking.
* :class:`EmbeddingProvider` — interface for a REAL connected
  embedding model. The default (:class:`NoEmbeddingProvider`) raises
  :class:`EmbeddingsUnavailableError` — **embeddings are never
  invented**. Tests supply deterministic fake vectors as *test data*,
  clearly labelled; production text->vector requires a connected
  provider.

Determinism: candidates are ranked by score DESC, then id ASC — equal
scores always return in the same order.
"""

from __future__ import annotations

import json
import math
import sqlite3
import struct
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Sequence

from .database import DatabaseEngine
from .errors import (
    DataValidationError,
    EmbeddingsUnavailableError,
    NamespaceError,
    VectorDimensionError,
    VectorError,
)
from .types import validate_namespace

__all__ = [
    "VectorRecord",
    "VectorMatch",
    "VectorStore",
    "SqliteVectorStore",
    "EmbeddingProvider",
    "NoEmbeddingProvider",
    "DeterministicTestEmbedder",
    "cosine_similarity",
    "dot_product",
    "METRICS",
]

METRICS = ("cosine", "dot")
_TABLE = "_data_vectors"


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# math helpers (pure python; vectors are list[float])
# ---------------------------------------------------------------------------
def _validate_vector(
    vector: Sequence[float], *, what: str = "vector"
) -> tuple[float, ...]:
    if not isinstance(vector, (list, tuple)):
        raise DataValidationError(
            f"{what} must be a list/tuple of floats",
            context={"got": type(vector).__name__},
        )
    if len(vector) == 0:
        raise DataValidationError(
            f"{what} must not be empty",
            context={},
        )
    out: list[float] = []
    for i, v in enumerate(vector):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise DataValidationError(
                f"{what}[{i}] is not a number",
                context={"index": i, "got": type(v).__name__},
            )
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            raise DataValidationError(
                f"{what}[{i}] is NaN/Inf",
                context={"index": i},
            )
        out.append(f)
    return tuple(out)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        raise VectorDimensionError(
            "cosine similarity dimension mismatch",
            context={"a": len(a), "b": len(b)},
        )
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def dot_product(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b):
        raise VectorDimensionError(
            "dot product dimension mismatch",
            context={"a": len(a), "b": len(b)},
        )
    return sum(x * y for x, y in zip(a, b))


# ---------------------------------------------------------------------------
# records
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class VectorRecord:
    """One stored vector with metadata."""

    id: str
    namespace: str
    vector: tuple[float, ...]
    metadata: Mapping[str, Any] = field(default_factory=dict)
    model: str = ""
    created_at: str = ""
    updated_at: str = ""

    @property
    def dimension(self) -> int:
        return len(self.vector)

    def as_dict(self, *, include_vector: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "namespace": self.namespace,
            "dimension": self.dimension,
            "metadata": dict(self.metadata),
            "model": self.model,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if include_vector:
            out["vector"] = list(self.vector)
        return out


@dataclass(frozen=True)
class VectorMatch:
    """A search hit: record + similarity score."""

    record: VectorRecord
    score: float

    def as_dict(self, *, include_vector: bool = False) -> dict[str, Any]:
        out = self.record.as_dict(include_vector=include_vector)
        out["score"] = self.score
        return out


# ---------------------------------------------------------------------------
# interface
# ---------------------------------------------------------------------------
class VectorStore(ABC):
    """Backend-neutral vector store contract."""

    @abstractmethod
    def upsert(self, record: VectorRecord) -> VectorRecord: ...

    @abstractmethod
    def upsert_batch(
        self, records: Iterable[VectorRecord]
    ) -> list[VectorRecord]: ...

    @abstractmethod
    def get(self, namespace: str, record_id: str) -> VectorRecord | None: ...

    @abstractmethod
    def delete(self, namespace: str, record_id: str) -> bool: ...

    @abstractmethod
    def delete_namespace(self, namespace: str) -> int: ...

    @abstractmethod
    def count(self, namespace: str | None = None) -> int: ...

    @abstractmethod
    def search(
        self,
        query: Sequence[float],
        *,
        namespace: str,
        k: int = 10,
        metric: str = "cosine",
        filters: Mapping[str, Any] | None = None,
        min_score: float | None = None,
    ) -> list[VectorMatch]: ...

    @abstractmethod
    def namespaces(self) -> tuple[str, ...]: ...


# ---------------------------------------------------------------------------
# SQLite backend
# ---------------------------------------------------------------------------
class SqliteVectorStore(VectorStore):
    """Real local vector store on top of the shared DatabaseEngine.

    Vectors are stored as little-endian float32 BLOBs (dimension is
    validated on write). Search loads only the requested namespace,
    applies metadata filters, scores, and returns a deterministic
    top-k.
    """

    def __init__(
        self,
        engine: DatabaseEngine,
        *,
        dimension: int | None = None,
        max_dimension: int | None = None,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._engine = engine
        self._dimension = int(dimension) if dimension is not None else None
        if self._dimension is not None and self._dimension < 1:
            raise DataValidationError(
                "vector dimension must be >= 1",
                context={"dimension": self._dimension},
            )
        self._max_dimension = int(max_dimension) if max_dimension else None
        self._emit = emit
        self._lock = threading.RLock()
        self._ensure_table()

    # -- schema -----------------------------------------------------------
    def _ensure_table(self) -> None:
        self._engine.execute(
            f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
            " namespace TEXT NOT NULL,"
            " id TEXT NOT NULL,"
            " dim INTEGER NOT NULL,"
            " model TEXT NOT NULL DEFAULT '',"
            " vector BLOB NOT NULL,"
            " metadata TEXT NOT NULL DEFAULT '{}',"
            " created_at TEXT NOT NULL,"
            " updated_at TEXT NOT NULL,"
            " PRIMARY KEY (namespace, id)"
            ")"
        )
        self._engine.execute(
            f"CREATE INDEX IF NOT EXISTS ix_{_TABLE}_ns "
            f"ON {_TABLE} (namespace)"
        )

    @property
    def dimension(self) -> int | None:
        return self._dimension

    # -- pack/unpack ------------------------------------------------------
    @staticmethod
    def _pack(vector: Sequence[float]) -> bytes:
        return struct.pack(f"<{len(vector)}f", *vector)

    @staticmethod
    def _unpack(blob: bytes, dim: int) -> tuple[float, ...]:
        expected = dim * 4
        if len(blob) != expected:
            raise VectorError(
                "stored vector blob has wrong size",
                context={"expected_bytes": expected, "actual": len(blob)},
            )
        return struct.unpack(f"<{dim}f", blob)

    def _check_dim(self, vector: Sequence[float]) -> tuple[float, ...]:
        vec = _validate_vector(vector)
        if self._max_dimension is not None and len(vec) > self._max_dimension:
            from .errors import DataLimitError

            raise DataLimitError(
                f"vector dimension {len(vec)} exceeds configured maximum "
                f"{self._max_dimension}",
                context={"dimension": len(vec),
                         "max": self._max_dimension},
            )
        if self._dimension is None:
            with self._lock:
                if self._dimension is None:
                    self._dimension = len(vec)
        elif len(vec) != self._dimension:
            raise VectorDimensionError(
                f"vector dimension {len(vec)} does not match store "
                f"dimension {self._dimension}",
                context={"expected": self._dimension, "got": len(vec)},
            )
        return vec

    # -- writes -----------------------------------------------------------
    def upsert(self, record: VectorRecord) -> VectorRecord:
        return self.upsert_batch([record])[0]

    def upsert_batch(
        self, records: Iterable[VectorRecord]
    ) -> list[VectorRecord]:
        items = list(records)
        if not items:
            return []
        now = _utcnow()
        out: list[VectorRecord] = []
        with self._lock:
            for rec in items:
                validate_namespace(rec.namespace)
                if not isinstance(rec.id, str) or not rec.id:
                    raise DataValidationError(
                        "vector record id must be a non-empty string",
                        context={"namespace": rec.namespace},
                    )
                vec = self._check_dim(rec.vector)
                existing = self.get(rec.namespace, rec.id)
                created = existing.created_at if existing else now
                meta_json = json.dumps(
                    dict(rec.metadata), sort_keys=True, default=str
                )
                try:
                    self._engine.execute(
                        f"INSERT OR REPLACE INTO {_TABLE} "
                        "(namespace, id, dim, model, vector, metadata, "
                        " created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            rec.namespace,
                            rec.id,
                            len(vec),
                            rec.model,
                            self._pack(vec),
                            meta_json,
                            created,
                            now,
                        ),
                    )
                except Exception as exc:  # noqa: BLE001 - typed wrap
                    raise VectorError(
                        f"vector upsert failed: {exc}",
                        context={"namespace": rec.namespace,
                                 "id": rec.id},
                    ) from exc
                out.append(
                    VectorRecord(
                        id=rec.id,
                        namespace=rec.namespace,
                        vector=vec,
                        metadata=dict(rec.metadata),
                        model=rec.model,
                        created_at=created,
                        updated_at=now,
                    )
                )
        if self._emit and out:
            self._emit(
                "data.vector.upserted",
                {"namespace": out[0].namespace, "count": len(out)},
            )
        return out

    # -- reads ------------------------------------------------------------
    def _row_to_record(self, row: Mapping[str, Any]) -> VectorRecord:
        return VectorRecord(
            id=str(row["id"]),
            namespace=str(row["namespace"]),
            vector=self._unpack(bytes(row["vector"]), int(row["dim"])),
            metadata=json.loads(row["metadata"] or "{}"),
            model=str(row.get("model", "")),
            created_at=str(row.get("created_at", "")),
            updated_at=str(row.get("updated_at", "")),
        )

    def get(self, namespace: str, record_id: str) -> VectorRecord | None:
        validate_namespace(namespace)
        row = self._engine.query_one(
            f"SELECT * FROM {_TABLE} WHERE namespace = ? AND id = ?",
            (namespace, record_id),
        )
        return self._row_to_record(row) if row else None

    def delete(self, namespace: str, record_id: str) -> bool:
        validate_namespace(namespace)
        with self._lock:
            cur = self._engine.execute(
                f"DELETE FROM {_TABLE} WHERE namespace = ? AND id = ?",
                (namespace, record_id),
            )
        return cur.rowcount > 0

    def delete_namespace(self, namespace: str) -> int:
        validate_namespace(namespace)
        with self._lock:
            cur = self._engine.execute(
                f"DELETE FROM {_TABLE} WHERE namespace = ?",
                (namespace,),
            )
        n = cur.rowcount
        if n and self._emit:
            self._emit(
                "data.vector.namespace_deleted",
                {"namespace": namespace, "count": n},
            )
        return n

    def count(self, namespace: str | None = None) -> int:
        if namespace is None:
            row = self._engine.query_one(
                f"SELECT COUNT(*) AS n FROM {_TABLE}"
            )
        else:
            validate_namespace(namespace)
            row = self._engine.query_one(
                f"SELECT COUNT(*) AS n FROM {_TABLE} WHERE namespace = ?",
                (namespace,),
            )
        return int(row["n"]) if row else 0

    def namespaces(self) -> tuple[str, ...]:
        rows = self._engine.query(
            f"SELECT DISTINCT namespace FROM {_TABLE} ORDER BY namespace"
        )
        return tuple(str(r["namespace"]) for r in rows)

    # -- search -----------------------------------------------------------
    @staticmethod
    def _matches_meta(meta: Mapping[str, Any], filters: Mapping[str, Any]) -> bool:
        for k, want in filters.items():
            have = meta.get(k)
            if isinstance(want, (list, tuple, set, frozenset)):
                if have not in want:
                    return False
            elif isinstance(want, Mapping):
                # operator form: {"$gte": 3}, {"$in": [...]} …
                for op, operand in want.items():
                    if op == "$gte":
                        if have is None or not (have >= operand):
                            return False
                    elif op == "$lte":
                        if have is None or not (have <= operand):
                            return False
                    elif op == "$gt":
                        if have is None or not (have > operand):
                            return False
                    elif op == "$lt":
                        if have is None or not (have < operand):
                            return False
                    elif op == "$in":
                        if have not in operand:
                            return False
                    elif op == "$ne":
                        if have == operand:
                            return False
                    else:
                        raise DataValidationError(
                            f"unsupported metadata operator {op!r}",
                            context={"operator": op},
                        )
            else:
                if have != want:
                    return False
        return True

    def search(
        self,
        query: Sequence[float],
        *,
        namespace: str,
        k: int = 10,
        metric: str = "cosine",
        filters: Mapping[str, Any] | None = None,
        min_score: float | None = None,
    ) -> list[VectorMatch]:
        validate_namespace(namespace)
        if metric not in METRICS:
            raise DataValidationError(
                f"unknown metric {metric!r}",
                context={"metric": metric, "allowed": list(METRICS)},
            )
        if not isinstance(k, int) or k < 1:
            raise DataValidationError(
                "k must be a positive integer", context={"k": repr(k)}
            )
        qvec = _validate_vector(query, what="query vector")
        store_dim = self._dimension
        if store_dim is not None and len(qvec) != store_dim:
            raise VectorDimensionError(
                f"query dimension {len(qvec)} does not match store "
                f"dimension {store_dim}",
                context={"expected": store_dim, "got": len(qvec)},
            )

        rows = self._engine.query(
            f"SELECT * FROM {_TABLE} WHERE namespace = ?",
            (namespace,),
        )
        score_fn = (
            cosine_similarity if metric == "cosine" else dot_product
        )
        matches: list[VectorMatch] = []
        for row in rows:
            rec = self._row_to_record(row)
            if len(rec.vector) != len(qvec):
                raise VectorDimensionError(
                    "stored vector dimension mismatch",
                    context={"id": rec.id, "expected": len(qvec),
                             "got": len(rec.vector)},
                )
            if filters and not self._matches_meta(rec.metadata, filters):
                continue
            score = score_fn(qvec, rec.vector)
            if min_score is not None and score < min_score:
                continue
            matches.append(VectorMatch(record=rec, score=score))

        # deterministic: score DESC, then id ASC
        matches.sort(key=lambda m: (-m.score, m.record.id))
        return matches[:k]

    def list_namespace(
        self, namespace: str, *, limit: int = 1000, offset: int = 0
    ) -> list[VectorRecord]:
        validate_namespace(namespace)
        rows = self._engine.query(
            f"SELECT * FROM {_TABLE} WHERE namespace = ? "
            "ORDER BY id LIMIT ? OFFSET ?",
            (namespace, limit, offset),
        )
        return [self._row_to_record(r) for r in rows]


# ---------------------------------------------------------------------------
# embeddings — never invented
# ---------------------------------------------------------------------------
class EmbeddingProvider(ABC):
    """Interface for a REAL connected embedding model."""

    @property
    @abstractmethod
    def model_id(self) -> str: ...

    @property
    @abstractmethod
    def dimension(self) -> int: ...

    @abstractmethod
    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]: ...


class NoEmbeddingProvider(EmbeddingProvider):
    """Default: no provider connected -> explicit failure, never fake."""

    @property
    def model_id(self) -> str:
        return "none"

    @property
    def dimension(self) -> int:
        return 0

    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        raise EmbeddingsUnavailableError(
            "no embedding provider is connected — text cannot be "
            "embedded here. Connect a real provider (or pass "
            "pre-computed vectors) instead of inventing embeddings.",
            context={"texts": len(texts)},
        )


class DeterministicTestEmbedder(EmbeddingProvider):
    """TEST-ONLY deterministic hash embedder.

    Produces reproducible pseudo-vectors from text via SHA-256 — it is
    **not** semantic, it exists so tests can exercise storage/search
    offline. Never wire this into production paths; the default
    :class:`NoEmbeddingProvider` guards those.
    """

    def __init__(self, dimension: int = 32, *, model_id: str = "test-hash") -> None:
        if dimension < 4:
            raise DataValidationError("test embedder needs dimension >= 4")
        self._dim = int(dimension)
        self._model = model_id

    @property
    def model_id(self) -> str:
        return self._model

    @property
    def dimension(self) -> int:
        return self._dim

    def embed(self, texts: Sequence[str]) -> list[tuple[float, ...]]:
        import hashlib as _hashlib

        out: list[tuple[float, ...]] = []
        for t in texts:
            digest = _hashlib.sha256(t.encode("utf-8")).digest()
            # expand digest to dimension floats in [-1, 1]
            vals: list[float] = []
            seed = digest
            while len(vals) < self._dim:
                for b in seed:
                    vals.append((b / 127.5) - 1.0)
                    if len(vals) >= self._dim:
                        break
                seed = _hashlib.sha256(seed).digest()
            out.append(tuple(vals[: self._dim]))
        return out


def embed_into_store(
    provider: EmbeddingProvider,
    store: SqliteVectorStore,
    namespace: str,
    items: Sequence[tuple[str, str, Mapping[str, Any]]],
) -> list[VectorRecord]:
    """Convenience: embed (id, text, metadata) triples into the store.

    Requires a connected provider — raises EmbeddingsUnavailableError
    with the default provider (no invented vectors, ever).
    """
    validate_namespace(namespace)
    if not items:
        return []
    texts = [t for _, t, _ in items]
    vectors = provider.embed(texts)
    if len(vectors) != len(items):
        raise VectorError(
            "embedding provider returned wrong count",
            context={"expected": len(items), "got": len(vectors)},
        )
    records = [
        VectorRecord(
            id=rid,
            namespace=namespace,
            vector=tuple(vec),
            metadata=dict(meta),
            model=provider.model_id,
        )
        for (rid, _text, meta), vec in zip(items, vectors)
    ]
    return store.upsert_batch(records)
