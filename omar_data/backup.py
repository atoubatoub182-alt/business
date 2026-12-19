"""Backup, restore & disaster resilience (tested end-to-end).

* ``backup_database``  — consistent snapshot via SQLite's online
  backup API (safe while the engine is in use), SHA-256 checksum,
  manifest with row counts + schema snapshot.
* ``backup_storage``   — archive every FileStorageEngine asset into a
  directory backup with a deterministic manifest hash.
* ``restore_database`` — verify checksum FIRST, restore into a
  separate target path (never clobbering the live file), re-open the
  restored copy and validate integrity + row counts before declaring
  success.
* ``restore_storage``  — re-import assets, verifying each checksum.
* Retention: keep-last-N with failed-backup cleanup (temp file never
  promoted to a final backup on error).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .database import DatabaseEngine, SqliteEngine
from .errors import BackupError, DataNotFoundError, RestoreError, StorageError
from .schema import SchemaRegistry
from .storage import FileStorageEngine, sha256_of

__all__ = ["BackupManager", "BackupManifest", "BackupInfo"]

_MANIFEST_NAME = "manifest.json"


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


@dataclass(frozen=True)
class BackupManifest:
    """What a backup claims to contain (verified on restore)."""

    backup_id: str
    kind: str  # "database" | "storage"
    created_at: str
    source: str
    sha256: str
    size_bytes: int
    row_counts: Mapping[str, int] = field(default_factory=dict)
    schema_snapshot: str = ""
    storage_manifest: Mapping[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "backup_id": self.backup_id,
            "kind": self.kind,
            "created_at": self.created_at,
            "source": self.source,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "row_counts": dict(self.row_counts),
            "schema_snapshot": self.schema_snapshot,
            "storage_manifest": dict(self.storage_manifest),
            "duration_ms": self.duration_ms,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "BackupManifest":
        return cls(
            backup_id=str(d["backup_id"]),
            kind=str(d["kind"]),
            created_at=str(d["created_at"]),
            source=str(d.get("source", "")),
            sha256=str(d["sha256"]),
            size_bytes=int(d["size_bytes"]),
            row_counts=dict(d.get("row_counts") or {}),
            schema_snapshot=str(d.get("schema_snapshot", "")),
            storage_manifest=dict(d.get("storage_manifest") or {}),
            duration_ms=float(d.get("duration_ms", 0.0)),
        )


@dataclass(frozen=True)
class BackupInfo:
    """A backup found on disk."""

    path: Path
    manifest: BackupManifest

    @property
    def data_path(self) -> Path:
        return self.path / "data.sqlite3"


class BackupManager:
    """Create / verify / restore backups for DB + file storage."""

    def __init__(
        self,
        engine: DatabaseEngine,
        *,
        storage: FileStorageEngine | None = None,
        registry: SchemaRegistry | None = None,
        backup_dir: str | os.PathLike[str] = "backups",
        keep: int = 5,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        if keep < 1:
            raise BackupError("keep must be >= 1", context={"keep": keep})
        self._engine = engine
        self._storage = storage
        self._registry = registry
        self._dir = Path(backup_dir)
        self._keep = keep
        self._emit = emit
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise BackupError(
                f"cannot create backup directory: {exc}",
                context={"backup_dir": str(self._dir)},
            ) from exc

    @property
    def backup_dir(self) -> Path:
        return self._dir

    # -- helpers ----------------------------------------------------------
    def _row_counts(self, engine: DatabaseEngine) -> dict[str, int]:
        tables = engine.query(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
        counts: dict[str, int] = {}
        for t in sorted(tables["name"] for t in tables):
            try:
                row = engine.query_one(f'SELECT COUNT(*) AS n FROM "{t}"')
                counts[t] = int(row["n"]) if row else 0
            except Exception:  # noqa: BLE001 - count best effort
                counts[t] = -1
        return counts

    def _new_backup_id(self) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
        return f"bak-{stamp}"

    # -- database backup --------------------------------------------------
    def backup_database(self, *, label: str = "") -> BackupInfo:
        """Consistent DB snapshot using sqlite3's backup API."""
        if not isinstance(self._engine, SqliteEngine):
            raise BackupError(
                "database backup requires the SQLite backend",
                context={"backend": getattr(
                    self._engine, "backend_name", "?")},
            )
        started = time.perf_counter()
        backup_id = self._new_backup_id() + (
            f"-{label}" if label else ""
        )
        target_dir = self._dir / backup_id
        tmp_dir = self._dir / f".{backup_id}.tmp"
        try:
            tmp_dir.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            raise BackupError(
                f"cannot create backup workspace: {exc}",
                context={"backup_id": backup_id},
            ) from exc

        data_path = tmp_dir / "data.sqlite3"
        try:
            # Prefer the engine's own connection (works for :memory:
            # and file databases alike); fall back to a path-based
            # copy for other backends that expose a file path.
            if hasattr(self._engine, "backup_to"):
                self._engine.backup_to(data_path)  # type: ignore[attr-defined]
            else:
                src = sqlite3.connect(self._engine.path, timeout=10.0)
                try:
                    dst = sqlite3.connect(str(data_path))
                    try:
                        src.backup(dst)
                        dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    finally:
                        dst.close()
                finally:
                    src.close()

            # verify the copy opens + passes integrity
            probe = sqlite3.connect(str(data_path))
            try:
                problems = [
                    r[0] for r in probe.execute("PRAGMA integrity_check")
                    if r[0] != "ok"
                ]
                if problems:
                    raise BackupError(
                        "backup copy failed integrity check",
                        context={"problems": problems[:3]},
                    )
                counts = {
                    t: probe.execute(
                        f'SELECT COUNT(*) FROM "{t}"'
                    ).fetchone()[0]
                    for (t,) in probe.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    )
                }
            finally:
                probe.close()

            digest = _sha256_file(data_path)
            size = data_path.stat().st_size
            schema_snap = (
                self._registry.snapshot_json() if self._registry else ""
            )
            manifest = BackupManifest(
                backup_id=backup_id,
                kind="database",
                created_at=_utcnow(),
                source=self._engine.path,
                sha256=digest,
                size_bytes=size,
                row_counts={k: int(v) for k, v in counts.items()},
                schema_snapshot=schema_snap,
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )
            (tmp_dir / _MANIFEST_NAME).write_text(
                json.dumps(manifest.as_dict(), indent=2, sort_keys=True),
                "utf-8",
            )
            # promote atomically-ish: rename whole dir
            if target_dir.exists():
                shutil.rmtree(target_dir)
            os.replace(tmp_dir, target_dir)
        except BackupError:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise
        except Exception as exc:  # noqa: BLE001 - any failure cleans up
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise BackupError(
                f"database backup failed: {exc}",
                context={"backup_id": backup_id},
            ) from exc

        self._prune()
        info = BackupInfo(
            path=target_dir,
            manifest=manifest,
        )
        if self._emit:
            self._emit(
                "data.backup.created",
                {"backup_id": backup_id, "kind": "database",
                 "sha256": digest[:16], "size_bytes": size},
            )
        return info

    # -- storage backup ---------------------------------------------------
    def backup_storage(self, *, label: str = "") -> BackupInfo:
        """Archive the file-storage tree with a checksummed manifest."""
        if self._storage is None:
            raise BackupError(
                "no storage engine attached to backup",
                context={},
            )
        started = time.perf_counter()
        backup_id = self._new_backup_id() + (
            f"-storage-{label}" if label else "-storage"
        )
        target_dir = self._dir / backup_id
        tmp_dir = self._dir / f".{backup_id}.tmp"
        blobs = tmp_dir / "blobs"
        try:
            blobs.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            raise BackupError(
                f"cannot create storage backup workspace: {exc}",
                context={"backup_id": backup_id},
            ) from exc
        try:
            entries = []
            total = 0
            for obj, blob_path in self._storage.iter_assets():
                rel = f"{obj.namespace}/{obj.sha256}.blob"
                dest = blobs / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(blob_path, dest)
                # verify the copy
                if sha256_of(dest.read_bytes()) != obj.sha256:
                    raise StorageError(
                        "storage backup checksum mismatch",
                        context={"key": obj.key[:64]},
                    )
                entries.append(
                    {
                        "namespace": obj.namespace,
                        "key": obj.key,
                        "size": obj.size,
                        "sha256": obj.sha256,
                        "content_type": obj.content_type,
                        "metadata": dict(obj.metadata),
                    }
                )
                total += obj.size
            entries.sort(key=lambda e: (e["namespace"], e["key"]))
            storage_manifest = {
                "objects": entries,
                "count": len(entries),
                "total_bytes": total,
            }
            blob_json = json.dumps(
                entries, sort_keys=True
            ).encode("utf-8")
            manifest = BackupManifest(
                backup_id=backup_id,
                kind="storage",
                created_at=_utcnow(),
                source=str(self._storage.root),
                sha256=hashlib.sha256(blob_json).hexdigest(),
                size_bytes=total,
                storage_manifest=storage_manifest,
                duration_ms=(time.perf_counter() - started) * 1000.0,
            )
            (tmp_dir / _MANIFEST_NAME).write_text(
                json.dumps(manifest.as_dict(), indent=2, sort_keys=True),
                "utf-8",
            )
            if target_dir.exists():
                shutil.rmtree(target_dir)
            os.replace(tmp_dir, target_dir)
        except Exception:
            # ANY failure (incl. unexpected) must not leave a partial
            # backup workspace behind
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise
        self._prune()
        info = BackupInfo(path=target_dir, manifest=manifest)
        if self._emit:
            self._emit(
                "data.backup.created",
                {"backup_id": backup_id, "kind": "storage",
                 "objects": len(entries)},
            )
        return info

    # -- listing / verification -------------------------------------------
    def list_backups(self, kind: str | None = None) -> list[BackupInfo]:
        out: list[BackupInfo] = []
        for d in sorted(self._dir.iterdir()) if self._dir.is_dir() else []:
            if not d.is_dir() or d.name.startswith("."):
                continue
            mf = d / _MANIFEST_NAME
            if not mf.is_file():
                continue
            try:
                manifest = BackupManifest.from_dict(
                    json.loads(mf.read_text("utf-8"))
                )
            except (OSError, ValueError, KeyError):
                continue
            if kind is None or manifest.kind == kind:
                out.append(BackupInfo(path=d, manifest=manifest))
        out.sort(key=lambda b: b.manifest.created_at, reverse=True)
        return out

    def verify_backup(self, info: BackupInfo) -> list[str]:
        """Re-hash a backup and validate its manifest. Problems list."""
        problems: list[str] = []
        mf = info.path / _MANIFEST_NAME
        if not mf.is_file():
            return ["manifest missing"]
        try:
            manifest = BackupManifest.from_dict(
                json.loads(mf.read_text("utf-8"))
            )
        except (OSError, ValueError, KeyError) as exc:
            return [f"manifest unreadable: {exc}"]
        if manifest.kind == "database":
            data = info.data_path
            if not data.is_file():
                return ["data file missing"]
            actual = _sha256_file(data)
            if actual != manifest.sha256:
                problems.append(
                    f"checksum mismatch: {actual[:16]} != "
                    f"{manifest.sha256[:16]}"
                )
            probe = sqlite3.connect(str(data))
            try:
                try:
                    rows = [
                        r[0]
                        for r in probe.execute("PRAGMA integrity_check")
                    ]
                except sqlite3.Error as exc:
                    # tampered/corrupt file — unreadable, not crashable
                    problems.append(f"integrity check failed: {exc}")
                    rows = ["unreadable"]
                if rows != ["ok"]:
                    problems.append(f"integrity: {rows[:3]}")
                for table, expected in manifest.row_counts.items():
                    try:
                        n = probe.execute(
                            f'SELECT COUNT(*) FROM "{table}"'
                        ).fetchone()[0]
                    except sqlite3.Error as exc:
                        problems.append(f"table {table}: {exc}")
                        continue
                    if int(n) != int(expected):
                        problems.append(
                            f"row count {table}: {n} != {expected}"
                        )
            finally:
                probe.close()
        elif manifest.kind == "storage":
            blobs = info.path / "blobs"
            if not blobs.is_dir():
                return ["blobs directory missing"]
            for entry in manifest.storage_manifest.get("objects", []):
                p = blobs / f"{entry['namespace']}/{entry['sha256']}.blob"
                if not p.is_file():
                    problems.append(f"missing blob for {entry['key'][:40]}")
                    continue
                if sha256_of(p.read_bytes()) != entry["sha256"]:
                    problems.append(
                        f"blob checksum for {entry['key'][:40]}"
                    )
        return problems

    # -- restore ----------------------------------------------------------
    def restore_database(
        self,
        info: BackupInfo,
        *,
        target_path: str | os.PathLike[str],
        verify_only: bool = False,
    ) -> dict[str, Any]:
        """Restore a DB backup into ``target_path`` (a NEW file).

        The live database is never touched. Verification runs against
        the restored copy: integrity + row counts vs manifest.
        """
        if info.manifest.kind != "database":
            raise RestoreError(
                "not a database backup",
                context={"kind": info.manifest.kind},
            )
        problems = self.verify_backup(info)
        if problems:
            raise RestoreError(
                "backup failed verification — refusing to restore",
                context={"problems": problems[:5]},
            )
        target = Path(target_path)
        if target.exists():
            raise RestoreError(
                "restore target already exists (refusing to overwrite)",
                context={"target": str(target)},
            )
        if verify_only:
            return {
                "verified": True,
                "restored": False,
                "target": str(target),
                "row_counts": dict(info.manifest.row_counts),
            }
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(info.data_path, target)
        except OSError as exc:
            raise RestoreError(
                f"restore copy failed: {exc}",
                context={"target": str(target)},
            ) from exc

        # post-restore validation on the copy
        try:
            probe = sqlite3.connect(str(target))
            try:
                rows = [
                    r[0] for r in probe.execute("PRAGMA integrity_check")
                ]
                if rows != ["ok"]:
                    raise RestoreError(
                        "restored database failed integrity check",
                        context={"result": rows[:3]},
                    )
                count_problems = []
                for table, expected in info.manifest.row_counts.items():
                    n = probe.execute(
                        f'SELECT COUNT(*) FROM "{table}"'
                    ).fetchone()[0]
                    if int(n) != int(expected):
                        count_problems.append(
                            f"{table}: {n} != {expected}"
                        )
                if count_problems:
                    raise RestoreError(
                        "restored row counts do not match manifest",
                        context={"mismatches": count_problems[:5]},
                    )
            finally:
                probe.close()
        except RestoreError:
            target.unlink(missing_ok=True)
            raise
        except sqlite3.Error as exc:
            target.unlink(missing_ok=True)
            raise RestoreError(
                f"restored database unreadable: {exc}",
                context={"target": str(target)},
            ) from exc

        result = {
            "verified": True,
            "restored": True,
            "target": str(target),
            "row_counts": dict(info.manifest.row_counts),
            "sha256": info.manifest.sha256,
        }
        if self._emit:
            self._emit(
                "data.backup.restored",
                {"backup_id": info.manifest.backup_id,
                 "target": str(target)},
            )
        return result

    def restore_storage(
        self, info: BackupInfo, *, target: FileStorageEngine
    ) -> dict[str, Any]:
        """Re-import a storage backup into ``target`` with checks."""
        if info.manifest.kind != "storage":
            raise RestoreError(
                "not a storage backup",
                context={"kind": info.manifest.kind},
            )
        problems = self.verify_backup(info)
        if problems:
            raise RestoreError(
                "backup failed verification — refusing to restore",
                context={"problems": problems[:5]},
            )
        blobs = info.path / "blobs"
        restored = 0
        skipped = 0
        for entry in info.manifest.storage_manifest.get("objects", []):
            p = blobs / f"{entry['namespace']}/{entry['sha256']}.blob"
            if not p.is_file():
                raise RestoreError(
                    "backup blob missing during restore",
                    context={"key": entry["key"][:40]},
                )
            data = p.read_bytes()
            target.restore_asset(
                entry["namespace"],
                entry["key"],
                data,
                expected_sha256=entry["sha256"],
                metadata=entry.get("metadata") or {},
            )
            restored += 1
        result = {
            "restored": restored,
            "skipped": skipped,
            "namespace_objects": info.manifest.storage_manifest.get(
                "count", restored
            ),
        }
        if self._emit:
            self._emit(
                "data.backup.restored",
                {"backup_id": info.manifest.backup_id,
                 "objects": restored, "kind": "storage"},
            )
        return result

    # -- retention ---------------------------------------------------------
    def _prune(self) -> None:
        """Keep the newest ``keep`` backups per kind; delete older."""
        all_bk = self.list_backups()
        by_kind: dict[str, list[BackupInfo]] = {}
        for b in all_bk:
            by_kind.setdefault(b.manifest.kind, []).append(b)
        for kind, items in by_kind.items():
            # already sorted newest-first
            for stale in items[self._keep :]:
                try:
                    shutil.rmtree(stale.path)
                except OSError:
                    pass  # best effort; next prune retries

    def prune(self) -> int:
        before = len(self.list_backups())
        self._prune()
        return before - len(self.list_backups())
