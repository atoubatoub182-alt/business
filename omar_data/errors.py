"""Typed errors for the Data Infrastructure layer.

Every failure that crosses a component boundary is one of these —
never a raw ``sqlite3``/``os``/``OSError``. Callers can branch on the
class, and every error carries a stable ``code`` plus a redaction-safe
``context`` mapping (mirrors :class:`omar_core.OmarError`).
"""

from __future__ import annotations

from typing import Any, Mapping

from omar_core import OmarError

__all__ = [
    "DataError",
    "DataConnectionError",
    "DataBusyError",
    "DataIntegrityError",
    "DataValidationError",
    "DataNotFoundError",
    "DataConflictError",
    "DataTransactionError",
    "DataLimitError",
    "SchemaError",
    "MigrationError",
    "StorageError",
    "PathNotAllowedError",
    "QuotaExceededError",
    "CacheBackendError",
    "BackendUnavailableError",
    "VectorError",
    "VectorDimensionError",
    "EmbeddingsUnavailableError",
    "BackupError",
    "RestoreError",
    "NamespaceError",
]


class DataError(OmarError):
    """Base class for all data-infrastructure errors."""

    default_code = "DATA_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            code=code or self.default_code,
            context=dict(context or {}),
        )


# -- database --------------------------------------------------------------
class DataConnectionError(DataError):
    """Cannot open/use a database connection."""

    default_code = "DATA_CONNECTION"


class DataBusyError(DataConnectionError):
    """Another writer holds the lock past the busy timeout."""

    default_code = "DATA_BUSY"


class DataIntegrityError(DataError):
    """Constraint violation reported by the storage engine."""

    default_code = "DATA_INTEGRITY"


class DataValidationError(DataError):
    """Input failed schema/type/constraint validation before storage."""

    default_code = "DATA_VALIDATION"


class DataNotFoundError(DataError):
    """Requested row/asset does not exist (in this namespace)."""

    default_code = "DATA_NOT_FOUND"


class DataConflictError(DataError):
    """Optimistic-concurrency version mismatch on update."""

    default_code = "DATA_CONFLICT"


class DataTransactionError(DataError):
    """Commit/rollback/savepoint failure."""

    default_code = "DATA_TRANSACTION"


class DataLimitError(DataError):
    """A configured resource limit was exceeded (page size, rows…)."""

    default_code = "DATA_LIMIT"


# -- schema & migrations ---------------------------------------------------
class SchemaError(DataError):
    """Schema definition, drift or compatibility failure."""

    default_code = "SCHEMA_ERROR"


class MigrationError(DataError):
    """Migration registration, ordering or execution failure."""

    default_code = "MIGRATION_ERROR"


# -- file storage ----------------------------------------------------------
class StorageError(DataError):
    """File/object storage failure."""

    default_code = "STORAGE_ERROR"


class PathNotAllowedError(StorageError):
    """A path escaped the configured storage root (traversal attempt)."""

    default_code = "PATH_NOT_ALLOWED"


class QuotaExceededError(StorageError):
    """Storage quota (global or per-namespace) would be exceeded."""

    default_code = "QUOTA_EXCEEDED"


# -- cache -----------------------------------------------------------------
class CacheBackendError(DataError):
    """Cache backend operation failed."""


class BackendUnavailableError(CacheBackendError):
    """A pluggable backend (e.g. Redis) is not available here.

    Raised *by design* — the interface is ready, the runtime is not.
    """

    default_code = "BACKEND_UNAVAILABLE"


# -- vectors ---------------------------------------------------------------
class VectorError(DataError):
    """Vector store failure."""

    default_code = "VECTOR_ERROR"


class VectorDimensionError(VectorError):
    """Query/record dimension does not match the store."""

    default_code = "VECTOR_DIMENSION"


class EmbeddingsUnavailableError(VectorError):
    """No embedding provider is connected — embeddings are never invented."""

    default_code = "EMBEDDINGS_UNAVAILABLE"


# -- backup ----------------------------------------------------------------
class BackupError(DataError):
    """Backup creation/verification failure."""

    default_code = "BACKUP_ERROR"


class RestoreError(DataError):
    """Restore or post-restore validation failure."""

    default_code = "RESTORE_ERROR"


# -- isolation -------------------------------------------------------------
class NamespaceError(DataError):
    """Invalid namespace or attempt to cross a namespace boundary."""

    default_code = "NAMESPACE_ERROR"
