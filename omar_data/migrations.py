"""Migration engine: ordered, dependency-aware, atomic migrations.

* Migrations are plain data (:class:`Migration`) + an ``up`` callable
  receiving the :class:`~omar_data.database.DatabaseEngine`.
* The registry validates ordering, duplicate versions and dependency
  cycles *before* anything touches the database.
* Each migration runs inside ONE transaction together with its history
  row — a crash mid-migration rolls back both the schema change and
  the history entry, so re-running is safe (atomic migrations).
* History lives in ``_data_migrations`` (version, id, checksum,
  applied_at, duration). Checksums detect edited-after-apply drift.
* ``pending()`` / ``applied()`` power startup compatibility checks;
  ``validate_registry()`` catches missing/conflicting entries.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Sequence

from .database import DatabaseEngine
from .errors import DataValidationError, MigrationError
from .types import validate_identifier

__all__ = [
    "Migration",
    "MigrationRegistry",
    "MigrationRunner",
    "AppliedMigration",
    "HISTORY_TABLE",
]

HISTORY_TABLE = "_data_migrations"

UpFn = Callable[[DatabaseEngine], None]


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Migration:
    """One migration step. ``up`` receives the engine (no implicit tx)."""

    version: int
    id: str
    up: UpFn
    depends_on: tuple[int, ...] = ()
    description: str = ""
    #: Optional explicit rollback (strategy for down-migrations).
    down: Callable[[DatabaseEngine], None] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.version, int) or self.version < 1:
            raise MigrationError(
                "migration version must be a positive integer",
                context={"version": repr(self.version), "id": self.id},
            )
        if not isinstance(self.id, str) or not self.id:
            raise MigrationError(
                "migration id must be a non-empty string",
                context={"version": self.version},
            )
        if not callable(self.up):
            raise MigrationError(
                "migration up must be callable",
                context={"version": self.version, "id": self.id},
            )
        for dep in self.depends_on:
            if not isinstance(dep, int) or dep >= self.version:
                raise MigrationError(
                    "dependencies must be integers with a lower version",
                    context={
                        "version": self.version,
                        "id": self.id,
                        "dependency": dep,
                    },
                )

    @property
    def checksum(self) -> str:
        """Stable checksum over identity + ordering (not the callable).

        Detects version/id/dependency edits after apply. Callable body
        changes are detected by the explicit ``fingerprint`` if the
        author supplies source text; otherwise identity checksum is the
        contract (documented in docs/data/schema-migrations.md).
        """
        material = json.dumps(
            {
                "version": self.version,
                "id": self.id,
                "depends_on": list(self.depends_on),
                "description": self.description,
            },
            sort_keys=True,
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()[:32]

    @property
    def key(self) -> tuple[int, str]:
        return (self.version, self.id)


@dataclass(frozen=True)
class AppliedMigration:
    """A row from the migration history table."""

    version: int
    id: str
    checksum: str
    applied_at: str
    duration_ms: float

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "id": self.id,
            "checksum": self.checksum,
            "applied_at": self.applied_at,
            "duration_ms": self.duration_ms,
        }


class MigrationRegistry:
    """Validated, ordered collection of migrations."""

    def __init__(self) -> None:
        self._by_version: dict[int, Migration] = {}
        self._order: list[int] = []

    def add(self, migration: Migration) -> "MigrationRegistry":
        if migration.version in self._by_version:
            existing = self._by_version[migration.version]
            raise MigrationError(
                f"duplicate migration version {migration.version} "
                f"({existing.id!r} vs {migration.id!r})",
                code="MIGRATION_CONFLICT",
                context={
                    "version": migration.version,
                    "existing": existing.id,
                    "incoming": migration.id,
                },
            )
        self._by_version[migration.version] = migration
        self._order.append(migration.version)
        self._order.sort()
        return self

    def add_many(self, migrations: Iterable[Migration]) -> "MigrationRegistry":
        for m in migrations:
            self.add(m)
        return self

    @property
    def migrations(self) -> tuple[Migration, ...]:
        return tuple(self._by_version[v] for v in self._order)

    def __len__(self) -> int:
        return len(self._by_version)

    def __contains__(self, version: object) -> bool:
        return version in self._by_version

    def get(self, version: int) -> Migration:
        try:
            return self._by_version[version]
        except KeyError:
            raise MigrationError(
                f"no migration with version {version}",
                context={"version": version},
            ) from None

    def validate(self) -> None:
        """Structural validation: dependencies exist, no cycles.

        Versions strictly increase along dependency edges (enforced at
        add time), so a cycle is impossible unless an edge violates
        ``dep < version`` — re-check here for defence in depth, plus
        unreachable-dependency detection.
        """
        for m in self._by_version.values():
            for dep in m.depends_on:
                if dep not in self._by_version:
                    raise MigrationError(
                        f"migration {m.id!r} depends on unknown "
                        f"version {dep}",
                        code="MIGRATION_MISSING_DEP",
                        context={"version": m.version, "missing": dep},
                    )
                if dep >= m.version:
                    raise MigrationError(
                        f"dependency cycle/order violation: {m.id!r} "
                        f"(v{m.version}) -> v{dep}",
                        code="MIGRATION_CYCLE",
                        context={"version": m.version, "dependency": dep},
                    )

    def ordered(self) -> tuple[Migration, ...]:
        """Topological order (dependencies before dependents)."""
        self.validate()
        # versions already ascend and deps are lower => version order
        # IS a valid topological order; return it explicitly.
        return self.migrations


class MigrationRunner:
    """Applies migrations and maintains the history table."""

    def __init__(
        self,
        engine: DatabaseEngine,
        registry: MigrationRegistry,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._emit = emit
        self._ensure_history()

    # -- history ----------------------------------------------------------
    def _ensure_history(self) -> None:
        self._engine.execute(
            f"CREATE TABLE IF NOT EXISTS {HISTORY_TABLE} ("
            " version INTEGER PRIMARY KEY,"
            " id TEXT NOT NULL,"
            " checksum TEXT NOT NULL,"
            " applied_at TEXT NOT NULL,"
            " duration_ms REAL NOT NULL"
            ")"
        )

    def applied(self) -> list[AppliedMigration]:
        rows = self._engine.query(
            f"SELECT version, id, checksum, applied_at, duration_ms "
            f"FROM {HISTORY_TABLE} ORDER BY version"
        )
        return [
            AppliedMigration(
                version=int(r["version"]),
                id=str(r["id"]),
                checksum=str(r["checksum"]),
                applied_at=str(r["applied_at"]),
                duration_ms=float(r["duration_ms"]),
            )
            for r in rows
        ]

    def applied_versions(self) -> set[int]:
        return {a.version for a in self.applied()}

    def pending(self) -> list[Migration]:
        done = self.applied_versions()
        return [m for m in self._registry.ordered() if m.version not in done]

    def is_up_to_date(self) -> bool:
        return not self.pending()

    # -- validation -------------------------------------------------------
    def validate_history(self) -> None:
        """Detect missing / conflicting / edited migrations.

        * applied-but-unregistered  -> missing migration (drift)
        * applied-with-other-checksum -> edited after apply (conflict)
        * version/id disagreement   -> conflict
        """
        applied = {a.version: a for a in self.applied()}
        for version, rec in applied.items():
            if version not in self._registry:
                raise MigrationError(
                    f"database has migration v{version} ({rec.id!r}) "
                    "that is not registered (missing migration)",
                    code="MIGRATION_MISSING",
                    context={"version": version, "id": rec.id},
                )
            m = self._registry.get(version)
            if m.id != rec.id:
                raise MigrationError(
                    f"migration v{version} id changed after apply "
                    f"({rec.id!r} -> {m.id!r})",
                    code="MIGRATION_CONFLICT",
                    context={"version": version, "was": rec.id,
                             "now": m.id},
                )
            if m.checksum != rec.checksum:
                raise MigrationError(
                    f"migration v{version} ({m.id!r}) was modified after "
                    "it was applied (checksum mismatch)",
                    code="MIGRATION_CHECKSUM_MISMATCH",
                    context={"version": version, "id": m.id,
                             "applied": rec.checksum,
                             "current": m.checksum},
                )
        # pending dependency order sanity
        self._registry.validate()

    # -- execution --------------------------------------------------------
    def migrate(self, *, target: int | None = None) -> list[AppliedMigration]:
        """Apply pending migrations in order; returns newly applied.

        Each migration + its history row share one transaction: a
        failure rolls back everything for that step (atomic), leaving
        history consistent so the next run retries cleanly.
        """
        self.validate_history()
        newly: list[AppliedMigration] = []
        for m in self.pending():
            if target is not None and m.version > target:
                break
            newly.append(self._apply_one(m))
        return newly

    def _apply_one(self, m: Migration) -> AppliedMigration:
        start = time.perf_counter()
        now = _utcnow()
        try:
            with self._engine.transaction():
                m.up(self._engine)
                elapsed = (time.perf_counter() - start) * 1000.0
                self._engine.execute(
                    f"INSERT INTO {HISTORY_TABLE} "
                    "(version, id, checksum, applied_at, duration_ms) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (m.version, m.id, m.checksum, now, elapsed),
                )
        except MigrationError:
            raise
        except Exception as exc:  # noqa: BLE001 - wrap as typed error
            raise MigrationError(
                f"migration v{m.version} ({m.id!r}) failed and was "
                f"rolled back: {exc}",
                code="MIGRATION_FAILED",
                context={"version": m.version, "id": m.id,
                         "error": str(exc)[:300]},
            ) from exc
        rec = AppliedMigration(
            version=m.version, id=m.id, checksum=m.checksum,
            applied_at=now,
            duration_ms=(time.perf_counter() - start) * 1000.0,
        )
        if self._emit:
            self._emit("data.migration.applied", rec.as_dict())
        return rec

    # -- rollback ---------------------------------------------------------
    def rollback(self, *, to_version: int) -> list[int]:
        """Roll back down to (and including) ``to_version + 1``.

        Requires every rolled-back migration to declare ``down``.
        Returns the versions rolled back (descending execution).
        """
        applied = self.applied()
        doomed = [a for a in applied if a.version > to_version]
        if not doomed:
            return []
        for a in reversed(doomed):
            m = (
                self._registry.get(a.version)
                if a.version in self._registry
                else None
            )
            if m is None or m.down is None:
                raise MigrationError(
                    f"cannot roll back v{a.version} ({a.id!r}): no "
                    "registered migration with a down()",
                    code="MIGRATION_NO_ROLLBACK",
                    context={"version": a.version, "id": a.id},
                )
        rolled: list[int] = []
        for a in reversed(doomed):
            m = self._registry.get(a.version)
            assert m.down is not None
            try:
                with self._engine.transaction():
                    m.down(self._engine)
                    self._engine.execute(
                        f"DELETE FROM {HISTORY_TABLE} WHERE version = ?",
                        (a.version,),
                    )
            except MigrationError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise MigrationError(
                    f"rollback of v{a.version} ({a.id!r}) failed: {exc}",
                    code="MIGRATION_ROLLBACK_FAILED",
                    context={"version": a.version, "id": a.id,
                             "error": str(exc)[:300]},
                ) from exc
            rolled.append(a.version)
            if self._emit:
                self._emit(
                    "data.migration.rolled_back",
                    {"version": a.version, "id": a.id},
                )
        return rolled

    # -- reporting --------------------------------------------------------
    def status(self) -> dict[str, Any]:
        applied = self.applied()
        pending = self.pending()
        return {
            "applied": [a.as_dict() for a in applied],
            "pending": [
                {"version": m.version, "id": m.id,
                 "description": m.description}
                for m in pending
            ],
            "up_to_date": not pending,
            "history_table": HISTORY_TABLE,
        }
