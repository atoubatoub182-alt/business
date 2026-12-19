"""AI OMAR Ω — Data Infrastructure (Phase 1.3).

A unified, tested data layer built directly on Phase 1.1 (Core
Architecture) and cooperating with Phase 1.2 (AI Intelligence Core):

* :mod:`omar_data.database`     — DatabaseEngine + SQLite backend
  (connections, transactions/savepoints, WAL, busy handling, health)
* :mod:`omar_data.repository`   — schema-driven CRUD/pagination/OCC
* :mod:`omar_data.schema`       — schema registry, DDL, drift checks
* :mod:`omar_data.migrations`   — ordered, atomic migration engine
* :mod:`omar_data.storage`      — atomic, checksummed file storage
* :mod:`omar_data.cache`        — unified cache (reuses omar_ai cache)
* :mod:`omar_data.vectors`      — vector store + similarity search
* :mod:`omar_data.versioning`   — record versions, lineage, audit
* :mod:`omar_data.integrity`    — validation, quarantine, Money types
* :mod:`omar_data.backup`       — backup/restore with verification
* :mod:`omar_data.security`     — namespaces, redaction, limits
* :mod:`omar_data.observability`— metrics, logs, correlation IDs
* :mod:`omar_data.module`       — DataInfrastructureModule (Phase 1.1)

Backends that are interface-only (PostgreSQL, Redis, external vector
engines) raise :class:`omar_data.BackendUnavailableError` by design —
they are never claimed to work.
"""

from __future__ import annotations

__version__ = "1.3.0"

from .backup import BackupInfo, BackupManager, BackupManifest
from .cache import (
    AiCacheBackend,
    CacheBackend,
    DataCache,
    MemoryCacheBackend,
    RedisCacheBackend,
)
from .database import (
    DatabaseEngine,
    DatabaseHealth,
    PostgresEngine,
    SqliteEngine,
    TransactionHandle,
    connect,
)
from .errors import (
    BackendUnavailableError,
    BackupError,
    CacheBackendError,
    DataBusyError,
    DataConflictError,
    DataConnectionError,
    DataError,
    DataIntegrityError,
    DataLimitError,
    DataNotFoundError,
    DataTransactionError,
    DataValidationError,
    EmbeddingsUnavailableError,
    MigrationError,
    NamespaceError,
    PathNotAllowedError,
    QuotaExceededError,
    RestoreError,
    SchemaError,
    StorageError,
    VectorDimensionError,
    VectorError,
)
from .integrity import (
    MISSING,
    Money,
    QuarantineStore,
    RecordValidator,
    SourceInfo,
    ValidationIssue,
    ValidationResult,
    quality_report,
    validate_currency,
    validate_event_time,
)
from .migrations import (
    AppliedMigration,
    Migration,
    MigrationRegistry,
    MigrationRunner,
)
from .module import SERVICE_IDS, DataInfrastructureModule, RepositoryFactory
from .observability import DataMonitor, DataOperation, new_correlation_id
from .repository import Repository, RowNotFound
from .schema import DDL, DriftReport, SchemaRegistry, validate_row
from .security import (
    DataClassification,
    NamespaceGuard,
    ResourceLimits,
    assert_namespace_access,
    classify_field,
    classify_payload,
    contains_secret_payload,
    is_sensitive_field,
    redact_payload,
    safe_join,
    secure_tempfile,
)
from .storage import (
    FileStorageEngine,
    RetentionPolicy,
    StorageObject,
    StorageStats,
    sha256_of,
)
from .types import (
    ColumnDef,
    FilterOp,
    FilterSpec,
    IndexDef,
    PageRequest,
    PageResult,
    SortSpec,
    TableSchema,
    validate_namespace,
)
from .versioning import (
    AuditEvent,
    ProvenanceStore,
    VersionRecord,
    content_hash,
)
from .vectors import (
    DeterministicTestEmbedder,
    EmbeddingProvider,
    NoEmbeddingProvider,
    SqliteVectorStore,
    VectorMatch,
    VectorRecord,
    VectorStore,
    cosine_similarity,
    dot_product,
)

__all__ = [
    "__version__",
    # database
    "DatabaseEngine", "SqliteEngine", "PostgresEngine", "DatabaseHealth",
    "TransactionHandle", "connect",
    # repository / schema
    "Repository", "RowNotFound", "SchemaRegistry", "DDL", "DriftReport",
    "validate_row",
    # migrations
    "Migration", "MigrationRegistry", "MigrationRunner",
    "AppliedMigration",
    # storage
    "FileStorageEngine", "StorageObject", "StorageStats",
    "RetentionPolicy", "sha256_of",
    # cache
    "DataCache", "CacheBackend", "AiCacheBackend", "MemoryCacheBackend",
    "RedisCacheBackend",
    # vectors
    "VectorStore", "SqliteVectorStore", "VectorRecord", "VectorMatch",
    "EmbeddingProvider", "NoEmbeddingProvider",
    "DeterministicTestEmbedder", "cosine_similarity", "dot_product",
    # versioning
    "ProvenanceStore", "VersionRecord", "AuditEvent", "content_hash",
    # integrity
    "Money", "MISSING", "SourceInfo", "RecordValidator",
    "QuarantineStore", "ValidationResult", "ValidationIssue",
    "quality_report", "validate_currency", "validate_event_time",
    # backup
    "BackupManager", "BackupManifest", "BackupInfo",
    # security
    "DataClassification", "NamespaceGuard", "ResourceLimits",
    "assert_namespace_access", "classify_field", "classify_payload",
    "contains_secret_payload", "is_sensitive_field", "redact_payload",
    "safe_join", "secure_tempfile",
    # observability
    "DataMonitor", "DataOperation", "new_correlation_id",
    # types
    "TableSchema", "ColumnDef", "IndexDef", "PageRequest", "PageResult",
    "SortSpec", "FilterSpec", "FilterOp", "validate_namespace",
    # module
    "DataInfrastructureModule", "RepositoryFactory", "SERVICE_IDS",
    # errors
    "DataError", "DataConnectionError", "DataBusyError",
    "DataIntegrityError", "DataValidationError", "DataNotFoundError",
    "DataConflictError", "DataTransactionError", "DataLimitError",
    "SchemaError", "MigrationError", "StorageError",
    "PathNotAllowedError", "QuotaExceededError", "CacheBackendError",
    "BackendUnavailableError", "VectorError", "VectorDimensionError",
    "EmbeddingsUnavailableError", "BackupError", "RestoreError",
    "NamespaceError",
]
