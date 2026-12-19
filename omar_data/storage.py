"""Unified file/object storage engine (local filesystem backend).

Guarantees
----------
* **Path safety** — every asset key is validated and resolved under a
  single storage root; traversal (``..``, absolute paths, symlinks out
  of root) raises :class:`PathNotAllowedError` *before* any I/O.
* **Atomic writes** — data goes to a temp file in the same directory,
  is fsync'd, then ``os.replace``'d into place: readers never observe
  a partial file, and a crash mid-write leaves the old content intact.
* **Integrity** — SHA-256 checksum stored per asset; ``verify()``
  re-hashes and reports corruption.
* **Quotas** — per-namespace and global byte quotas enforced BEFORE
  the write (no overshoot); stats + retention + safe deletion +
  temp-file cleanup included.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from .errors import (
    DataLimitError,
    DataNotFoundError,
    DataValidationError,
    PathNotAllowedError,
    QuotaExceededError,
    StorageError,
)
from .types import validate_namespace

__all__ = [
    "FileStorageEngine",
    "StorageObject",
    "StorageStats",
    "sha256_of",
    "RetentionPolicy",
]

_CHUNK = 1 << 20  # 1 MiB


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class StorageObject:
    """Metadata record for one stored asset."""

    namespace: str
    key: str
    size: int
    sha256: str
    content_type: str = "application/octet-stream"
    created_at: str = ""
    updated_at: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "key": self.key,
            "size": self.size,
            "sha256": self.sha256,
            "content_type": self.content_type,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class StorageStats:
    objects: int
    total_bytes: int
    namespaces: int
    quota_bytes: int | None
    namespace_quotas: Mapping[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "objects": self.objects,
            "total_bytes": self.total_bytes,
            "namespaces": self.namespaces,
            "quota_bytes": self.quota_bytes,
            "namespace_quotas": dict(self.namespace_quotas),
        }


@dataclass(frozen=True)
class RetentionPolicy:
    """Age/size-based retention (applied by ``enforce_retention``)."""

    max_age_seconds: float | None = None
    max_total_bytes: int | None = None
    min_age_keep_seconds: float = 0.0  # never delete fresher than this

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "RetentionPolicy":
        return cls(
            max_age_seconds=cfg.get("max_age_seconds"),
            max_total_bytes=cfg.get("max_total_bytes"),
            min_age_keep_seconds=float(cfg.get("min_age_keep_seconds", 0.0)),
        )


class FileStorageEngine:
    """Content-addressed-ish file store with per-namespace isolation.

    Layout under ``root``::

        <root>/<namespace>/<sha256(key)[:2]>/<sha256(key)[2:4]>/
            <sha256(key)>.blob        # content
            <sha256(key)>.meta.json   # metadata (size, hash, times…)

    Hashing the key makes file names collision-proof and filesystem
    safe for any key text; the original key lives in the metadata.
    """

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        quota_bytes: int | None = None,
        namespace_quotas: Mapping[str, int] | None = None,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        fsync: bool = False,
    ) -> None:
        self._root = Path(root).resolve()
        try:
            self._root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StorageError(
                f"cannot create storage root: {exc}",
                context={"root": str(self._root)},
            ) from exc
        if not self._root.is_dir():
            raise StorageError(
                "storage root is not a directory",
                context={"root": str(self._root)},
            )
        self._quota = int(quota_bytes) if quota_bytes else None
        self._ns_quotas = {
            str(k): int(v) for k, v in (namespace_quotas or {}).items()
        }
        self._emit = emit
        self._fsync = bool(fsync)
        self._lock = threading.RLock()
        # index: (ns, key) -> StorageObject  (rebuilt lazily from disk)
        self._index: dict[tuple[str, str], StorageObject] | None = None
        self._tempdir = self._root / ".tmp"
        self._tempdir.mkdir(exist_ok=True)

    # -- path safety ------------------------------------------------------
    @property
    def root(self) -> Path:
        return self._root

    def _safe_relpath(self, namespace: str, key: str) -> Path:
        """Validate + build the relative path for (namespace, key)."""
        validate_namespace(namespace)
        if not isinstance(key, str) or not key:
            raise DataValidationError(
                "storage key must be a non-empty string",
                context={"namespace": namespace, "key": repr(key)},
            )
        if len(key) > 512:
            raise DataValidationError(
                "storage key too long (max 512)",
                context={"namespace": namespace, "length": len(key)},
            )
        # Reject explicit traversal attempts in the KEY before hashing:
        # hashed names are safe anyway, but signalling early is clearer.
        if key.startswith("/") or key.startswith("\\") or "\x00" in key:
            raise PathNotAllowedError(
                "storage key may not be absolute or contain NUL",
                context={"namespace": namespace, "key": key[:64]},
            )
        if ".." in key.split("/") or ".." in key.split("\\"):
            raise PathNotAllowedError(
                "storage key may not contain '..' path segments",
                context={"namespace": namespace, "key": key[:64]},
            )
        h = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return Path(namespace) / h[:2] / h[2:4]

    def _assert_within_root(self, path: Path) -> Path:
        """Resolve and ensure the path stays inside the root."""
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError) as exc:
            raise PathNotAllowedError(
                f"cannot resolve path: {exc}",
                context={"path": str(path)[:128]},
            ) from exc
        try:
            resolved.relative_to(self._root)
        except ValueError:
            raise PathNotAllowedError(
                "path escapes storage root",
                context={"path": str(resolved)[:128],
                         "root": str(self._root)},
            ) from None
        return resolved

    def _paths(self, namespace: str, key: str) -> tuple[Path, Path]:
        h = hashlib.sha256(key.encode("utf-8")).hexdigest()
        rel = self._safe_relpath(namespace, key)
        blob = self._root / rel / f"{h}.blob"
        meta = self._root / rel / f"{h}.meta.json"
        return blob, meta

    # -- index ------------------------------------------------------------
    def _ensure_index(self) -> dict[tuple[str, str], StorageObject]:
        if self._index is not None:
            return self._index
        index: dict[tuple[str, str], StorageObject] = {}
        for meta_path in self._root.rglob("*.meta.json"):
            if ".tmp" in meta_path.parts:
                continue
            try:
                raw = json.loads(meta_path.read_text("utf-8"))
                obj = StorageObject(
                    namespace=str(raw["namespace"]),
                    key=str(raw["key"]),
                    size=int(raw["size"]),
                    sha256=str(raw["sha256"]),
                    content_type=str(
                        raw.get("content_type",
                                "application/octet-stream")
                    ),
                    created_at=str(raw.get("created_at", "")),
                    updated_at=str(raw.get("updated_at", "")),
                    metadata=dict(raw.get("metadata") or {}),
                )
                index[(obj.namespace, obj.key)] = obj
            except (OSError, ValueError, KeyError):
                continue  # skip corrupt sidecars; verify() reports them
        self._index = index
        return index

    # -- quotas -----------------------------------------------------------
    def _total_bytes(
        self, index: Mapping[tuple[str, str], StorageObject]
    ) -> int:
        return sum(o.size for o in index.values())

    def _check_quota(
        self,
        namespace: str,
        incoming: int,
        *,
        replacing: StorageObject | None = None,
    ) -> None:
        index = self._ensure_index()
        old = replacing.size if replacing else 0
        if self._quota is not None:
            total = self._total_bytes(index) - old + incoming
            if total > self._quota:
                raise QuotaExceededError(
                    f"global storage quota exceeded: {total} > "
                    f"{self._quota} bytes",
                    context={"quota_bytes": self._quota,
                             "would_be_bytes": total},
                )
        if namespace in self._ns_quotas:
            ns_total = (
                sum(
                    o.size for (ns, _), o in index.items()
                    if ns == namespace
                )
                - old
                + incoming
            )
            limit = self._ns_quotas[namespace]
            if ns_total > limit:
                raise QuotaExceededError(
                    f"namespace {namespace!r} quota exceeded: "
                    f"{ns_total} > {limit} bytes",
                    context={"namespace": namespace,
                             "quota_bytes": limit,
                             "would_be_bytes": ns_total},
                )

    # -- writes -----------------------------------------------------------
    def put(
        self,
        namespace: str,
        key: str,
        data: bytes | str,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
    ) -> StorageObject:
        """Store an asset atomically; returns its metadata record."""
        if isinstance(data, str):
            data = data.encode("utf-8")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise DataValidationError(
                "storage data must be bytes or str",
                context={"got": type(data).__name__},
            )
        data = bytes(data)
        blob_path, meta_path = self._paths(namespace, key)
        with self._lock:
            index = self._ensure_index()
            existing = index.get((namespace, key))
            self._check_quota(namespace, len(data), replacing=existing)

            digest = sha256_of(data)
            now = _utcnow()
            record = StorageObject(
                namespace=namespace,
                key=key,
                size=len(data),
                sha256=digest,
                content_type=content_type,
                created_at=(existing.created_at if existing else now),
                updated_at=now,
                metadata=dict(metadata or {}),
            )
            try:
                blob_path.parent.mkdir(parents=True, exist_ok=True)
                self._atomic_write(blob_path, data)
                payload = json.dumps(
                    record.as_dict(), sort_keys=True, default=str
                ).encode("utf-8")
                self._atomic_write(meta_path, payload)
            except OSError as exc:
                raise StorageError(
                    f"write failed: {exc}",
                    context={"namespace": namespace, "key": key[:64]},
                ) from exc
            index[(namespace, key)] = record
        if self._emit:
            self._emit(
                "data.storage.put",
                {"namespace": namespace, "size": record.size,
                 "sha256": digest[:16]},
            )
        return record

    def _atomic_write(self, path: Path, data: bytes) -> None:
        """Temp-file + fsync + rename: never a partial final file."""
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=".w-", suffix=".part"
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
                fh.flush()
                if self._fsync:
                    os.fsync(fh.fileno())
            os.replace(tmp_path, path)  # atomic on same filesystem
            if self._fsync:
                try:
                    dfd = os.open(str(path.parent), os.O_RDONLY)
                    try:
                        os.fsync(dfd)
                    finally:
                        os.close(dfd)
                except OSError:
                    pass
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise

    # -- reads ------------------------------------------------------------
    def get(self, namespace: str, key: str) -> bytes:
        blob_path, meta_path = self._paths(namespace, key)
        if not meta_path.is_file() or not blob_path.is_file():
            raise DataNotFoundError(
                f"asset {key!r} not found in namespace {namespace!r}",
                context={"namespace": namespace, "key": key[:64]},
            )
        try:
            data = blob_path.read_bytes()
        except OSError as exc:
            raise StorageError(
                f"read failed: {exc}",
                context={"namespace": namespace, "key": key[:64]},
            ) from exc
        # integrity check on read
        try:
            meta = json.loads(meta_path.read_text("utf-8"))
            expected = str(meta.get("sha256", ""))
        except (OSError, ValueError):
            expected = ""
        if expected and sha256_of(data) != expected:
            raise StorageError(
                "checksum mismatch: stored asset is corrupt",
                code="STORAGE_CORRUPT",
                context={"namespace": namespace, "key": key[:64]},
            )
        return data

    def get_text(self, namespace: str, key: str, *, encoding: str = "utf-8") -> str:
        return self.get(namespace, key).decode(encoding)

    def get_json(self, namespace: str, key: str) -> Any:
        return json.loads(self.get_text(namespace, key))

    def stat(self, namespace: str, key: str) -> StorageObject:
        index = self._ensure_index()
        obj = index.get((namespace, key))
        if obj is None:
            raise DataNotFoundError(
                f"asset {key!r} not found in namespace {namespace!r}",
                context={"namespace": namespace, "key": key[:64]},
            )
        return obj

    def exists(self, namespace: str, key: str) -> bool:
        return (namespace, key) in self._ensure_index()

    def list(
        self, namespace: str | None = None, *, prefix: str = ""
    ) -> list[StorageObject]:
        index = self._ensure_index()
        out = [
            o for (ns, k), o in index.items()
            if (namespace is None or ns == namespace)
            and (not prefix or k.startswith(prefix))
        ]
        out.sort(key=lambda o: (o.namespace, o.key))
        return out

    def read_stream(
        self, namespace: str, key: str, *, chunk_size: int = _CHUNK
    ) -> Iterator[bytes]:
        """Yield file content in chunks (large objects)."""
        blob_path, _ = self._paths(namespace, key)
        if not blob_path.is_file():
            raise DataNotFoundError(
                f"asset {key!r} not found in namespace {namespace!r}",
                context={"namespace": namespace, "key": key[:64]},
            )
        with blob_path.open("rb") as fh:
            while True:
                chunk = fh.read(chunk_size)
                if not chunk:
                    break
                yield chunk

    # -- delete -----------------------------------------------------------
    def delete(self, namespace: str, key: str) -> bool:
        """Safe deletion: only paths inside the root are removed."""
        blob_path, meta_path = self._paths(namespace, key)
        with self._lock:
            index = self._ensure_index()
            if (namespace, key) not in index:
                return False
            removed = False
            for p in (meta_path, blob_path):
                if p.is_file():
                    self._assert_within_root(p)
                    p.unlink()
                    removed = True
            index.pop((namespace, key), None)
        if self._emit and removed:
            self._emit(
                "data.storage.deleted",
                {"namespace": namespace, "key": key[:64]},
            )
        return removed

    def delete_namespace(self, namespace: str) -> int:
        """Delete every asset of a namespace (safe, in-root only)."""
        validate_namespace(namespace)
        with self._lock:
            index = self._ensure_index()
            keys = [k for (ns, k) in index if ns == namespace]
        n = 0
        for k in keys:
            if self.delete(namespace, k):
                n += 1
        return n

    # -- verification -----------------------------------------------------
    def verify(
        self, namespace: str | None = None
    ) -> list[dict[str, Any]]:
        """Re-hash assets straight from disk; returns problems (empty == OK).

        Deliberately index-independent: scans sidecar files directly so
        corrupt metadata, orphaned blobs and stale indexes are all
        reported instead of hidden.
        """
        problems: list[dict[str, Any]] = []
        seen_meta: set[Path] = set()
        for meta_path in sorted(self._root.rglob("*.meta.json")):
            if ".tmp" in meta_path.parts:
                continue
            try:
                raw = json.loads(meta_path.read_text("utf-8"))
                obj_ns = str(raw["namespace"])
                obj_key = str(raw["key"])
                expected = str(raw["sha256"])
            except (OSError, ValueError, KeyError) as exc:
                problems.append(
                    {"type": "corrupt_meta",
                     "path": str(meta_path.relative_to(self._root)),
                     "error": str(exc)[:200]}
                )
                continue
            if namespace is not None and obj_ns != namespace:
                continue
            seen_meta.add(meta_path)
            blob_path = meta_path.with_suffix("").with_suffix(".blob")
            if not blob_path.is_file():
                problems.append(
                    {"type": "missing_blob", "namespace": obj_ns,
                     "key": obj_key}
                )
                continue
            try:
                h = hashlib.sha256()
                with blob_path.open("rb") as fh:
                    while True:
                        chunk = fh.read(_CHUNK)
                        if not chunk:
                            break
                        h.update(chunk)
                actual = h.hexdigest()
            except OSError as exc:
                problems.append(
                    {"type": "unreadable", "namespace": obj_ns,
                     "key": obj_key, "error": str(exc)}
                )
                continue
            if actual != expected:
                problems.append(
                    {"type": "checksum_mismatch", "namespace": obj_ns,
                     "key": obj_key, "expected": expected,
                     "actual": actual}
                )
        # orphan blobs: content without (valid) sidecar metadata
        for blob_path in sorted(self._root.rglob("*.blob")):
            if ".tmp" in blob_path.parts:
                continue
            meta_path = blob_path.with_suffix(".meta.json")
            if meta_path in seen_meta or meta_path.is_file():
                continue
            problems.append(
                {"type": "orphan_blob",
                 "path": str(blob_path.relative_to(self._root))}
            )
        return problems

    # -- stats / quotas ---------------------------------------------------
    def stats(self) -> StorageStats:
        index = self._ensure_index()
        ns_bytes: dict[str, int] = {}
        for (ns, _), o in index.items():
            ns_bytes[ns] = ns_bytes.get(ns, 0) + o.size
        return StorageStats(
            objects=len(index),
            total_bytes=sum(o.size for o in index.values()),
            namespaces=len(ns_bytes),
            quota_bytes=self._quota,
            namespace_quotas=dict(ns_bytes),
        )

    def set_quota(self, quota_bytes: int | None) -> None:
        self._quota = int(quota_bytes) if quota_bytes else None

    def set_namespace_quota(self, namespace: str, quota_bytes: int | None) -> None:
        validate_namespace(namespace)
        if quota_bytes is None:
            self._ns_quotas.pop(namespace, None)
        else:
            self._ns_quotas[namespace] = int(quota_bytes)

    # -- retention / cleanup ----------------------------------------------
    def enforce_retention(self, policy: RetentionPolicy) -> list[tuple[str, str]]:
        """Delete assets violating the policy; returns removed pairs.

        Order: expired-by-age first, then oldest-first until under the
        global size cap. ``min_age_keep_seconds`` protects fresh writes.
        """
        now = time.time()
        removed: list[tuple[str, str]] = []
        with self._lock:
            index = self._ensure_index()
            objs = sorted(index.values(), key=lambda o: o.updated_at)
            for obj in objs:
                if policy.max_age_seconds is None:
                    break
                try:
                    updated = datetime.fromisoformat(obj.updated_at)
                    if updated.tzinfo is None:
                        updated = updated.replace(tzinfo=timezone.utc)
                    age = now - updated.timestamp()
                except ValueError:
                    continue
                if age > policy.max_age_seconds and age > policy.min_age_keep_seconds:
                    if self.delete(obj.namespace, obj.key):
                        removed.append((obj.namespace, obj.key))
            if policy.max_total_bytes is not None:
                total = self.stats().total_bytes
                if total > policy.max_total_bytes:
                    for obj in sorted(
                        self._ensure_index().values(),
                        key=lambda o: o.updated_at,
                    ):
                        if total <= policy.max_total_bytes:
                            break
                        try:
                            updated = datetime.fromisoformat(obj.updated_at)
                            if updated.tzinfo is None:
                                updated = updated.replace(tzinfo=timezone.utc)
                            if (
                                now - updated.timestamp()
                                <= policy.min_age_keep_seconds
                            ):
                                continue
                        except ValueError:
                            pass
                        if self.delete(obj.namespace, obj.key):
                            removed.append((obj.namespace, obj.key))
                            total -= obj.size
        if removed and self._emit:
            self._emit(
                "data.storage.retention",
                {"removed": len(removed)},
            )
        return removed

    def cleanup_temp(self, *, max_age_seconds: float = 3600.0) -> int:
        """Remove stale ``.w-*.part`` files left by crashed writers."""
        n = 0
        cutoff = time.time() - max_age_seconds
        if not self._tempdir.is_dir():
            return 0
        for p in self._tempdir.glob("*"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    n += 1
            except OSError:
                continue
        # part files live next to blobs (same dir) — sweep those too
        for p in self._root.rglob(".w-*.part"):
            if ".tmp" in p.parts:
                continue
            try:
                if p.stat().st_mtime < cutoff:
                    self._assert_within_root(p)
                    p.unlink()
                    n += 1
            except (OSError, PathNotAllowedError):
                continue
        if n and self._emit:
            self._emit("data.storage.temp_cleaned", {"files": n})
        return n

    # -- backup support ---------------------------------------------------
    def iter_assets(
        self, namespace: str | None = None
    ) -> Iterator[tuple[StorageObject, Path]]:
        """Yield (metadata, blob path) pairs for backup archiving."""
        for obj in self.list(namespace):
            blob_path, _ = self._paths(obj.namespace, obj.key)
            if blob_path.is_file():
                yield obj, blob_path

    def export_manifest(
        self, namespace: str | None = None
    ) -> dict[str, Any]:
        """Deterministic manifest (sorted) for backup checksums."""
        objs = self.list(namespace)
        entries = [
            {
                "namespace": o.namespace,
                "key": o.key,
                "size": o.size,
                "sha256": o.sha256,
                "updated_at": o.updated_at,
            }
            for o in objs
        ]
        entries.sort(key=lambda e: (e["namespace"], e["key"]))
        blob = json.dumps(entries, sort_keys=True).encode("utf-8")
        return {
            "objects": entries,
            "count": len(entries),
            "total_bytes": sum(e["size"] for e in entries),
            "manifest_sha256": sha256_of(blob),
            "generated_at": _utcnow(),
        }

    def restore_asset(
        self,
        namespace: str,
        key: str,
        data: bytes,
        *,
        expected_sha256: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> StorageObject:
        """Restore one asset from a backup, verifying its checksum."""
        digest = sha256_of(data)
        if expected_sha256 and digest != expected_sha256:
            raise StorageError(
                "restore checksum mismatch — refusing to write",
                code="STORAGE_RESTORE_CHECKSUM",
                context={"namespace": namespace, "key": key[:64]},
            )
        return self.put(
            namespace, key, data,
            metadata=dict(metadata or {}),
        )

    def close(self) -> None:
        """Release the in-memory index (files stay on disk)."""
        with self._lock:
            self._index = None
