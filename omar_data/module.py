"""DataInfrastructureModule — official Phase 1.1 integration point.

Registers the data layer's services through ``ModuleContext`` (real
ownership, no bypass), reads module-scoped config, publishes ``data.*``
events on the shared EventBus, and reports health through the core
rollup.

Isolation guarantees:

* Every component is built per-module-instance — two ``CoreEngine``
  s never share state (no module-level mutable globals).
* Database/storage failure degrades *this* module (FAILED/DEGRADED
  health + ``data.*.failed`` events) — the CoreEngine keeps running.
* When the AI module is present, ``ai.cache`` is REUSED as the cache
  backend (one cache in the project); otherwise a local ResponseCache
  instance of the same class is created.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping

from omar_ai.cache import CachePolicy, ResponseCache
from omar_core import (
    DependencyKind,
    DependencySpec,
    HealthStatus,
    ModuleContext,
    ModuleError,
    ModuleHealth,
    ModuleMetadata,
    ServiceLifetime,
)
from omar_core.module import Module

from .backup import BackupManager
from .cache import AiCacheBackend, DataCache, MemoryCacheBackend
from .database import DatabaseEngine, SqliteEngine
from .errors import DataError, DataValidationError
from .integrity import QuarantineStore, RecordValidator
from .migrations import MigrationRegistry, MigrationRunner
from .observability import DataMonitor
from .repository import Repository
from .schema import SchemaRegistry
from .security import ResourceLimits, redact_payload
from .storage import FileStorageEngine, RetentionPolicy
from .types import TableSchema, validate_namespace
from .versioning import ProvenanceStore
from .vectors import SqliteVectorStore

SERVICE_IDS = (
    "data.database",
    "data.schema",
    "data.migrations",
    "data.storage",
    "data.cache",
    "data.vectors",
    "data.repository",
    "data.provenance",
    "data.backup",
    "data.integrity",
    "data.monitor",
    "data.limits",
)

_DEFAULT_DB_PATH = "data/omar-data.sqlite3"
_DEFAULT_STORAGE_ROOT = "data/storage"
_DEFAULT_BACKUP_DIR = "data/backups"


class RepositoryFactory:
    """Creates :class:`Repository` instances bound to this module's
    engine + a namespace (the isolation boundary)."""

    def __init__(self, module: "DataInfrastructureModule") -> None:
        self._module = module

    def create(
        self, schema: TableSchema, *, namespace: str = "default"
    ) -> Repository:
        validate_namespace(namespace)
        # ensure the table exists (idempotent CREATE IF NOT EXISTS) —
        # a repository is usable immediately after create()
        self._module.register_schema(schema)
        engine = self._module.database
        return Repository(
            engine, schema, namespace=namespace,
            limits=self._module.limits,
        )


class DataInfrastructureModule(Module):
    """Owns the data layer lifecycle for one engine."""

    metadata = ModuleMetadata(
        id="data.infrastructure",
        name="Data Infrastructure Core",
        version="1.3.0",
        dependencies=(
            DependencySpec(
                name="events",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="publishes data.* lifecycle and audit events",
            ),
            DependencySpec(
                name="config",
                kind=DependencyKind.SERVICE,
                required=False,
                reason=(
                    "reads module-scoped settings; falls back to "
                    "conservative defaults"
                ),
            ),
            DependencySpec(
                name="ai.cache",
                kind=DependencyKind.SERVICE,
                required=False,
                reason=(
                    "reuses the AI response cache as the unified cache "
                    "backend when the AI module is present"
                ),
            ),
        ),
        capabilities=(
            "data.database:query",
            "data.storage:objects",
            "data.vectors:search",
            "data.provenance:history",
            "data.backup:create",
            "data.migrations:run",
            "data.cache:entries",
        ),
        description=(
            "Database engine (SQLite), repository layer, schema & "
            "migration management, unified storage, cache integration, "
            "vector store, versioning/provenance, integrity/quality, "
            "backup/restore, security isolation and data observability."
        ),
    )

    def __init__(self) -> None:
        self._context: ModuleContext | None = None
        self._lock = threading.RLock()
        self._engine: DatabaseEngine | None = None
        self._schema: SchemaRegistry | None = None
        self._migrations: MigrationRunner | None = None
        self._storage: FileStorageEngine | None = None
        self._cache: DataCache | None = None
        self._vectors: SqliteVectorStore | None = None
        self._provenance: ProvenanceStore | None = None
        self._backup: BackupManager | None = None
        self._quarantine: QuarantineStore | None = None
        self._monitor: DataMonitor | None = None
        self._limits: ResourceLimits = ResourceLimits()
        self._repos: RepositoryFactory | None = None
        self._migration_registry: MigrationRegistry | None = None
        self._init_error: str = ""
        self._started = False

    # -- accessors (raise when not initialized) ---------------------------
    @property
    def database(self) -> DatabaseEngine:
        return self._require("database", self._engine)

    @property
    def schemas(self) -> SchemaRegistry:
        return self._require("schema", self._schema)

    @property
    def storage(self) -> FileStorageEngine:
        return self._require("storage", self._storage)

    @property
    def cache(self) -> DataCache:
        return self._require("cache", self._cache)

    @property
    def vectors(self) -> SqliteVectorStore:
        return self._require("vectors", self._vectors)

    @property
    def provenance(self) -> ProvenanceStore:
        return self._require("provenance", self._provenance)

    @property
    def backup(self) -> BackupManager:
        return self._require("backup", self._backup)

    @property
    def monitor(self) -> DataMonitor:
        return self._require("monitor", self._monitor)

    @property
    def repositories(self) -> RepositoryFactory:
        return self._require("repositories", self._repos)

    @property
    def quarantine(self) -> QuarantineStore:
        return self._require("quarantine", self._quarantine)

    @property
    def limits(self) -> ResourceLimits:
        return self._limits

    def _require(self, name: str, value: Any) -> Any:
        if value is None:
            raise ModuleError(
                f"data component {name!r} unavailable "
                "(module not initialized)",
                context={"module": self.metadata.id, "component": name},
            )
        return value

    def _ctx(self) -> ModuleContext:
        if self._context is None:
            raise ModuleError(
                "data module context not available "
                "(initialize not called)",
                context={"module": self.metadata.id},
            )
        return self._context

    def _emit(self, event: str, payload: Mapping[str, Any]) -> None:
        if self._context is None:
            return
        self._context.emit(event, redact_payload(dict(payload)))

    def _cfg(self) -> dict[str, Any]:
        return dict(self._ctx().config or {})

    # -- lifecycle --------------------------------------------------------
    def initialize(self, context: ModuleContext) -> None:
        self._context = context
        with self._lock:
            if self._started:
                self._teardown()
            try:
                self._build(self._cfg())
                self._init_error = ""
                self._started = True
            except DataError as exc:
                self._init_error = str(exc)
                self._teardown()
                self._emit(
                    "data.module.start_failed",
                    {"error": str(exc)[:300],
                     "code": getattr(exc, "code", "")},
                )
                raise
        self._emit(
            "data.module.started",
            {
                "database": getattr(self._engine, "path", ""),
                "storage": str(self._storage.root)
                if self._storage else "",
            },
        )

    def activate(self) -> None:
        self._emit("data.module.activated", {})

    def suspend(self, reason: str) -> None:
        self._emit("data.module.suspended", {"reason": str(reason)[:120]})

    def resume(self) -> None:
        self._emit("data.module.resumed", {})

    def shutdown(self, reason: str) -> None:
        with self._lock:
            had = self._started
            errors = self._teardown()
            self._emit(
                "data.module.stopped",
                {"reason": str(reason)[:120], "had_service": had,
                 "errors": errors},
            )

    def _teardown(self) -> list[str]:
        errors: list[str] = []
        if self._engine is not None:
            try:
                self._engine.close()
            except Exception as exc:  # noqa: BLE001 - teardown must finish
                errors.append(f"db close: {type(exc).__name__}: {exc}")
        if self._storage is not None:
            try:
                self._storage.close()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"storage close: {type(exc).__name__}: {exc}")
        self._engine = None
        self._schema = None
        self._migrations = None
        self._storage = None
        self._cache = None
        self._vectors = None
        self._provenance = None
        self._backup = None
        self._quarantine = None
        self._monitor = None
        self._repos = None
        self._migration_registry = None
        self._started = False
        return errors

    # -- construction -----------------------------------------------------
    def _build(self, cfg: Mapping[str, Any]) -> None:
        with self._lock:
            db_cfg = dict(cfg.get("database", {}))
            storage_cfg = dict(cfg.get("storage", {}))
            cache_cfg = dict(cfg.get("cache", {}))
            limits_cfg = dict(cfg.get("limits", {}))
            backup_cfg = dict(cfg.get("backup", {}))
            retention_cfg = dict(cfg.get("retention", {}))

            self._limits = ResourceLimits.from_config(limits_cfg)
            self._monitor = DataMonitor(
                max_logs=int(cfg.get("max_logs", 1000)),
                emit=self._emit,
            )
            # Global storage quota also honours the limits config.
            if limits_cfg.get("max_storage_bytes") is not None:
                storage_cfg.setdefault(
                    "quota_bytes", limits_cfg["max_storage_bytes"]
                )

            # ---- database engine --------------------------------------
            path = str(db_cfg.get("path", _DEFAULT_DB_PATH))
            try:
                self._engine = SqliteEngine(
                    path,
                    timeout=float(db_cfg.get("timeout", 5.0)),
                    busy_timeout_ms=int(
                        db_cfg.get("busy_timeout_ms", 5_000)
                    ),
                    wal=bool(db_cfg.get("wal", True)),
                    foreign_keys=bool(
                        db_cfg.get("foreign_keys", True)
                    ),
                )
            except DataError:
                raise
            except Exception as exc:  # noqa: BLE001 - typed wrap
                raise DataError(
                    f"database initialization failed: {exc}",
                    code="DATA_INIT_FAILED",
                    context={"path": path},
                ) from exc

            # ---- schema + migrations ----------------------------------
            self._schema = SchemaRegistry(
                self._engine, owner=self.metadata.id
            )
            self._migration_registry = MigrationRegistry()
            # module-provided migrations (config is data-only, not code)
            self._migrations = MigrationRunner(
                self._engine, self._migration_registry, emit=self._emit
            )
            # consume anything stashed before initialize()
            pending_schemas = getattr(self, "_pending_schemas", None)
            if pending_schemas:
                for s in pending_schemas:
                    self._schema.register(s, replace=True)
                self._pending_schemas = []
            pending_migrations = getattr(self, "_pending_migrations", None)
            if pending_migrations:
                self._migration_registry.add_many(pending_migrations)
                self._pending_migrations = []
            self._apply_registered_migrations(cfg)

            # ---- storage ----------------------------------------------
            root = str(storage_cfg.get("root", _DEFAULT_STORAGE_ROOT))
            quota = storage_cfg.get("quota_bytes")
            ns_quotas = storage_cfg.get("namespace_quotas") or {}
            self._storage = FileStorageEngine(
                root,
                quota_bytes=int(quota) if quota else None,
                namespace_quotas={
                    str(k): int(v) for k, v in dict(ns_quotas).items()
                },
                emit=self._emit,
                fsync=bool(storage_cfg.get("fsync", False)),
            )
            if retention_cfg:
                policy = RetentionPolicy.from_config(retention_cfg)
                self._storage.enforce_retention(policy)

            # ---- cache (reuse AI cache when present) -------------------
            ai_cache = None
            if self._context is not None:
                ai_cache = self._context.try_resolve("ai.cache")
            if isinstance(ai_cache, ResponseCache):
                backend = AiCacheBackend(ai_cache)
            else:
                backend = MemoryCacheBackend(
                    CachePolicy.from_config(cache_cfg)
                )
            self._cache = DataCache(
                backend,
                emit=self._emit,
                default_ttl_seconds=(
                    float(cache_cfg["default_ttl_seconds"])
                    if "default_ttl_seconds" in cache_cfg
                    else None
                ),
            )

            # ---- vectors / provenance / quarantine ---------------------
            dim = cfg.get("vector_dimension")
            self._vectors = SqliteVectorStore(
                self._engine,
                dimension=int(dim) if dim else None,
                max_dimension=self._limits.max_vector_dimension,
                emit=self._emit,
            )
            self._provenance = ProvenanceStore(
                self._engine, emit=self._emit
            )
            self._quarantine = QuarantineStore(self._engine)

            # ---- backup -----------------------------------------------
            self._backup = BackupManager(
                self._engine,
                storage=self._storage,
                registry=self._schema,
                backup_dir=str(
                    backup_cfg.get("dir", _DEFAULT_BACKUP_DIR)
                ),
                keep=int(backup_cfg.get("keep", 5)),
                emit=self._emit,
            )

            # ---- repositories -----------------------------------------
            self._repos = RepositoryFactory(self)

            # ---- register official services (ownership = this module) --
            self._register_services()

    def _register_services(self) -> None:
        assert self._engine is not None
        assert self._schema is not None
        assert self._migrations is not None
        assert self._storage is not None
        assert self._cache is not None
        assert self._vectors is not None
        assert self._provenance is not None
        assert self._backup is not None
        assert self._quarantine is not None
        assert self._monitor is not None
        assert self._repos is not None

        reg = self._ctx().register
        reg("data.database", lambda: self._require("database", self._engine),
            lifetime=ServiceLifetime.SINGLETON,
            interface=DatabaseEngine,
            metadata={"purpose": "database engine (SQLite backend)"})
        reg("data.schema", lambda: self._require("schema", self._schema),
            lifetime=ServiceLifetime.SINGLETON,
            interface=SchemaRegistry,
            metadata={"purpose": "schema registry & drift checks"})
        reg("data.migrations",
            lambda: self._require("migrations", self._migrations),
            lifetime=ServiceLifetime.SINGLETON,
            interface=MigrationRunner,
            metadata={"purpose": "ordered atomic migrations"})
        reg("data.storage", lambda: self._require("storage", self._storage),
            lifetime=ServiceLifetime.SINGLETON,
            interface=FileStorageEngine,
            metadata={"purpose": "atomic checksummed file storage"})
        reg("data.cache", lambda: self._require("cache", self._cache),
            lifetime=ServiceLifetime.SINGLETON,
            interface=DataCache,
            metadata={"purpose": "unified cache (reuses ai.cache)"})
        reg("data.vectors", lambda: self._require("vectors", self._vectors),
            lifetime=ServiceLifetime.SINGLETON,
            interface=SqliteVectorStore,
            metadata={"purpose": "vector store & similarity search"})
        reg("data.repository",
            lambda: self._require("repositories", self._repos),
            lifetime=ServiceLifetime.SINGLETON,
            interface=RepositoryFactory,
            metadata={"purpose": "schema-driven repository factory"})
        reg("data.provenance",
            lambda: self._require("provenance", self._provenance),
            lifetime=ServiceLifetime.SINGLETON,
            interface=ProvenanceStore,
            metadata={"purpose": "version history, lineage, audit"})
        reg("data.backup", lambda: self._require("backup", self._backup),
            lifetime=ServiceLifetime.SINGLETON,
            interface=BackupManager,
            metadata={"purpose": "backup/restore with verification"})
        reg("data.integrity",
            lambda: self._require("quarantine", self._quarantine),
            lifetime=ServiceLifetime.SINGLETON,
            interface=QuarantineStore,
            metadata={"purpose": "quarantine & quality intake"})
        reg("data.monitor", lambda: self._require("monitor", self._monitor),
            lifetime=ServiceLifetime.SINGLETON,
            interface=DataMonitor,
            metadata={"purpose": "data metrics, logs, correlation"})
        reg("data.limits", lambda: self._limits,
            lifetime=ServiceLifetime.SINGLETON,
            interface=ResourceLimits,
            metadata={"purpose": "resource limit enforcement"})

    def _apply_registered_migrations(self, cfg: Mapping[str, Any]) -> None:
        """Run schema DDL for core tables registered by this module.

        Migrations added by *other* modules are registered on their own
        ``MigrationRegistry`` through ``register_migrations`` before
        engine start (documented extension point).
        """
        assert self._schema is not None
        assert self._migrations is not None
        for schema in self.core_schemas():
            self._schema.register(schema, replace=True)
        # Apply DDL idempotently (CREATE IF NOT EXISTS) so a fresh DB
        # and an upgraded DB both converge; the migration history table
        # tracks module migrations registered via register_migrations().
        for stmt in self._schema.ddl_statements():
            self._engine.execute(stmt)  # type: ignore[union-attr]
        if cfg.get("auto_migrate", True):
            self._migrations.migrate()

    def core_schemas(self) -> tuple[TableSchema, ...]:
        """Schemas owned by the data module itself (system tables)."""
        return ()

    # -- extension points -------------------------------------------------
    def register_schema(self, schema: TableSchema) -> None:
        """Register an additional table schema (before or after init).

        Safe to call before ``initialize`` (stored for build) or after
        (applied immediately). Future modules register their own
        tables here — no engine changes needed.
        """
        with self._lock:
            if self._schema is not None:
                self._schema.register(schema, replace=True)
                if self._engine is not None:
                    from .schema import DDL

                    self._engine.execute(DDL.create_table(schema))
                    for idx in schema.indexes:
                        self._engine.execute(
                            DDL.create_index(
                                schema.name, idx.columns,
                                unique=idx.unique, name=idx.name,
                            )
                        )
            else:
                # pre-init: stash via a pending list consumed at build
                pending = getattr(self, "_pending_schemas", None)
                if pending is None:
                    pending = []
                    self._pending_schemas = pending
                pending.append(schema)

    def register_migrations(self, *migrations: Any) -> None:
        """Register migrations on this module's registry (pre-init
        stash or immediate apply)."""
        with self._lock:
            if self._migration_registry is not None:
                self._migration_registry.add_many(migrations)
                if self._migrations is not None:
                    self._migrations.migrate()
            else:
                pending = getattr(self, "_pending_migrations", None)
                if pending is None:
                    pending = []
                    self._pending_migrations = pending
                pending.extend(migrations)

    # -- health -----------------------------------------------------------
    def health(self) -> ModuleHealth:
        """Never raises: inspection errors degrade to DEGRADED."""
        if not self._started or self._engine is None:
            status = (
                HealthStatus.UNKNOWN
                if not self._init_error
                else HealthStatus.DEGRADED
            )
            return ModuleHealth(
                status=status,
                message=self._init_error or "not initialized",
                details={"module": self.metadata.id},
            )
        try:
            db_health = self._engine.health()
            details: dict[str, Any] = {
                "module": self.metadata.id,
                "database": db_health.as_dict(),
            }
            problems: list[str] = []
            if not db_health.healthy:
                problems.append(f"database: {db_health.detail}")

            if self._storage is not None:
                stats = self._storage.stats()
                details["storage"] = stats.as_dict()
                storage_problems = self._storage.verify()
                if storage_problems:
                    problems.append(
                        f"storage: {len(storage_problems)} corrupt asset(s)"
                    )
                    details["storage_problems"] = storage_problems[:5]

            if self._cache is not None:
                details["cache"] = self._cache.snapshot()

            if self._vectors is not None:
                details["vectors"] = {
                    "count": self._vectors.count(),
                    "namespaces": list(self._vectors.namespaces()),
                }

            if self._monitor is not None:
                details["monitor"] = self._monitor.snapshot()

            if problems:
                return ModuleHealth(
                    status=HealthStatus.DEGRADED,
                    message="; ".join(problems)[:240],
                    details=details,
                )
            return ModuleHealth(
                status=HealthStatus.OK,
                message="database healthy",
                details=details,
            )
        except Exception as exc:  # noqa: BLE001 - health must never raise
            return ModuleHealth(
                status=HealthStatus.DEGRADED,
                message=(
                    f"health inspection failed: {type(exc).__name__}: "
                    f"{str(exc)[:160]}"
                ),
                details={"module": self.metadata.id},
            )


__all__ = ["DataInfrastructureModule", "SERVICE_IDS", "RepositoryFactory"]
