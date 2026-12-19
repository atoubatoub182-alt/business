"""Data security: isolation boundaries, redaction, audit, limits.

* Namespace isolation is THE access boundary: repositories, caches,
  vector stores and storage all require a namespace; cross-namespace
  attempts raise :class:`~omar_data.errors.NamespaceError` — and even
  a mis-derived key can't leak because every backend double-checks.
* Secret redaction reuses Phase 1.2's ``omar_ai.redaction`` — one
  redaction implementation, not two.
* Sensitive-data classification drives storage decisions (what may be
  written where, what may be cached).
* Secure temp files (0600, private dir), resource limits, and a
  central audit trail via :class:`~omar_data.versioning.ProvenanceStore`.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from omar_ai.redaction import contains_secret, redact, scrub_text

from .errors import (
    DataLimitError,
    DataValidationError,
    NamespaceError,
    PathNotAllowedError,
)
from .types import validate_namespace

__all__ = [
    "DataClassification",
    "classify_field",
    "classify_payload",
    "is_sensitive_field",
    "assert_namespace_access",
    "NamespaceGuard",
    "ResourceLimits",
    "secure_tempfile",
    "safe_join",
    "redact_payload",
    "contains_secret_payload",
    "SENSITIVE_FIELD_PATTERNS",
]

# ---------------------------------------------------------------------------
# classification
# ---------------------------------------------------------------------------
class DataClassification:
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    SECRET = "secret"

    ALL = (PUBLIC, INTERNAL, CONFIDENTIAL, SECRET)


#: field-name fragments that make a value sensitive by default
SENSITIVE_FIELD_PATTERNS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "private_key",
    "credential",
    "ssn",
    "social_security",
    "card_number",
    "cardnumber",
    "cvv",
    "pin",
)


def is_sensitive_field(name: str) -> bool:
    lowered = str(name).lower()
    return any(pat in lowered for pat in SENSITIVE_FIELD_PATTERNS)


def classify_field(name: str) -> str:
    lowered = str(name).lower()
    if any(pat in lowered for pat in SENSITIVE_FIELD_PATTERNS):
        return DataClassification.SECRET
    if lowered in ("email", "phone", "address", "name", "dob"):
        return DataClassification.CONFIDENTIAL
    if (
        lowered == "id"
        or lowered.endswith("_id")
        or lowered in ("created_at", "updated_at", "version")
    ):
        return DataClassification.PUBLIC
    return DataClassification.INTERNAL


def classify_payload(payload: Mapping[str, Any]) -> str:
    """Highest classification across all fields."""
    levels = [classify_field(k) for k in payload]
    order = list(DataClassification.ALL)
    for level in reversed(order):
        if level in levels:
            return level
    return DataClassification.PUBLIC


def redact_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Redact secrets via the ONE project redaction implementation."""
    return redact(dict(payload))


def contains_secret_payload(payload: Mapping[str, Any]) -> bool:
    return contains_secret(dict(payload))


# ---------------------------------------------------------------------------
# namespace access control
# ---------------------------------------------------------------------------
def assert_namespace_access(
    granted: str, requested: str, *, actor: str = ""
) -> str:
    """Raise unless ``requested`` is within the granted namespace.

    Boundary rule: exact match, or ``requested`` is a strict child of
    ``granted`` (``finance`` may access ``finance.instruments`` but
    never ``treasury`` or ``financex``).
    """
    granted = validate_namespace(granted)
    requested = validate_namespace(requested)
    if requested == granted:
        return requested
    if requested.startswith(granted + "."):
        return requested
    raise NamespaceError(
        f"namespace access denied: {requested!r} outside {granted!r}",
        context={"granted": granted, "requested": requested,
                 "actor": actor},
    )


@dataclass
class NamespaceGuard:
    """Callable guard bound to one granted namespace."""

    granted: str
    actor: str = ""
    denials: list[dict[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.granted = validate_namespace(self.granted)

    def check(self, namespace: str) -> str:
        try:
            return assert_namespace_access(
                self.granted, namespace, actor=self.actor
            )
        except NamespaceError as exc:
            self.denials.append(
                {
                    "requested": namespace,
                    "granted": self.granted,
                    "actor": self.actor,
                }
            )
            raise

    def __call__(self, namespace: str) -> str:
        return self.check(namespace)


# ---------------------------------------------------------------------------
# resource limits
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ResourceLimits:
    """Conservative hard caps applied by the data layer."""

    max_page_size: int = 1_000
    max_rows_per_statement: int = 10_000
    max_blob_bytes: int = 64 * 1024 * 1024        # 64 MiB
    max_storage_bytes: int | None = None           # global quota
    max_vector_dimension: int = 4_096
    max_namespace_bytes: int | None = None

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "ResourceLimits":
        def _opt_int(key: str) -> int | None:
            v = cfg.get(key)
            return int(v) if v is not None else None

        return cls(
            max_page_size=int(cfg.get("max_page_size", 1_000)),
            max_rows_per_statement=int(
                cfg.get("max_rows_per_statement", 10_000)
            ),
            max_blob_bytes=int(
                cfg.get("max_blob_bytes", 64 * 1024 * 1024)
            ),
            max_storage_bytes=_opt_int("max_storage_bytes"),
            max_vector_dimension=int(
                cfg.get("max_vector_dimension", 4_096)
            ),
            max_namespace_bytes=_opt_int("max_namespace_bytes"),
        )

    def check_page_size(self, limit: int) -> int:
        if limit > self.max_page_size:
            raise DataLimitError(
                f"page size {limit} exceeds limit {self.max_page_size}",
                context={"limit": limit, "max": self.max_page_size},
            )
        return limit

    def check_blob_size(self, size: int) -> int:
        if size > self.max_blob_bytes:
            raise DataLimitError(
                f"blob {size} bytes exceeds limit {self.max_blob_bytes}",
                context={"size": size, "max": self.max_blob_bytes},
            )
        return size

    def check_row_count(self, n: int) -> int:
        if n > self.max_rows_per_statement:
            raise DataLimitError(
                f"{n} rows exceed per-statement limit "
                f"{self.max_rows_per_statement}",
                context={"rows": n, "max": self.max_rows_per_statement},
            )
        return n

    def check_vector_dim(self, dim: int) -> int:
        if dim > self.max_vector_dimension:
            raise DataLimitError(
                f"vector dimension {dim} exceeds limit "
                f"{self.max_vector_dimension}",
                context={"dimension": dim,
                         "max": self.max_vector_dimension},
            )
        return dim


# ---------------------------------------------------------------------------
# safe paths / temp files
# ---------------------------------------------------------------------------
def safe_join(root: str | os.PathLike[str], *parts: str) -> Path:
    """Join under ``root``, rejecting traversal. Returns resolved path."""
    base = Path(root).resolve()
    current = base
    for part in parts:
        if not part or part in (".",):
            continue
        if part == ".." or "/" in part or "\\" in part or "\x00" in part:
            raise PathNotAllowedError(
                "unsafe path component",
                context={"component": str(part)[:64]},
            )
        current = current / part
    try:
        resolved = current.resolve()
    except (OSError, RuntimeError) as exc:
        raise PathNotAllowedError(
            f"cannot resolve path: {exc}",
            context={"parts": [str(p)[:32] for p in parts]},
        ) from exc
    try:
        resolved.relative_to(base)
    except ValueError:
        raise PathNotAllowedError(
            "path escapes root",
            context={"root": str(base)},
        ) from None
    return resolved


def secure_tempfile(
    *, suffix: str = "", prefix: str = "omar-data-",
    directory: str | os.PathLike[str] | None = None,
) -> tuple[int, str]:
    """Create a private temp file (0600) — caller owns fd + path."""
    kwargs: dict[str, Any] = {
        "suffix": suffix,
        "prefix": prefix,
    }
    if directory is not None:
        Path(directory).mkdir(parents=True, exist_ok=True)
        kwargs["dir"] = str(directory)
    fd, path = tempfile.mkstemp(**kwargs)
    try:
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # 0600
    except OSError:
        os.close(fd)
        Path(path).unlink(missing_ok=True)
        raise
    return fd, path


def secure_tempdir(
    *, suffix: str = "", prefix: str = "omar-data-",
    directory: str | os.PathLike[str] | None = None,
) -> str:
    """Create a private temp directory (0700)."""
    kwargs: dict[str, Any] = {
        "suffix": suffix,
        "prefix": prefix,
    }
    if directory is not None:
        Path(directory).mkdir(parents=True, exist_ok=True)
        kwargs["dir"] = str(directory)
    path = tempfile.mkdtemp(**kwargs)
    try:
        os.chmod(path, 0o700)
    except OSError:
        Path(path).rmdir()
        raise
    return path


# ---------------------------------------------------------------------------
# audit helper (wired to ProvenanceStore by the module)
# ---------------------------------------------------------------------------
def audit_event(
    emit: Callable[[str, Mapping[str, Any]], None] | None,
    action: str,
    *,
    namespace: str,
    detail: Mapping[str, Any],
    correlation_id: str = "",
) -> None:
    """Emit a redacted data.audit event (never raw secrets)."""
    if emit is None:
        return
    emit(
        "data.audit",
        redact_payload(
            {
                "action": action,
                "namespace": namespace,
                "correlation_id": correlation_id,
                **dict(detail),
            }
        ),
    )
