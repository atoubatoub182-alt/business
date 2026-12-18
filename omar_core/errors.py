"""Structured error hierarchy for AI OMAR Ω Core Architecture.

Every failure raised by the core carries a stable ``code``, a human
readable message and a ``context`` mapping so callers can react
programmatically without parsing strings.  Exceptions are never
silently swallowed by the core: they are either propagated or
recorded in health/diagnostics output.
"""

from __future__ import annotations

from typing import Any


class OmarError(Exception):
    """Base class for all AI OMAR Ω errors."""

    code: str = "OMAR_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.context: dict[str, Any] = dict(context or {})

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"[{self.code}] {self.message}"

    def with_context(self, **extra: Any) -> "OmarError":
        """Return a copy enriched with additional context (non-mutating)."""
        clone = type(self)(self.message, code=self.code, context={**self.context, **extra})
        return clone


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


class ConfigurationError(OmarError):
    code = "CONFIGURATION_ERROR"


# ---------------------------------------------------------------------------
# Modules
# ---------------------------------------------------------------------------


class ModuleError(OmarError):
    code = "MODULE_ERROR"


class DuplicateModuleError(ModuleError):
    code = "DUPLICATE_MODULE"


class ModuleNotFoundError(ModuleError):
    code = "MODULE_NOT_FOUND"


class IncompatibleModuleError(ModuleError):
    code = "INCOMPATIBLE_MODULE"


class InvalidTransitionError(ModuleError):
    code = "INVALID_TRANSITION"


class ModuleInitializationError(ModuleError):
    code = "MODULE_INITIALIZATION_FAILED"


class ModuleShutdownError(ModuleError):
    code = "MODULE_SHUTDOWN_FAILED"


class ModuleValidationError(ModuleError):
    code = "MODULE_VALIDATION_FAILED"


# ---------------------------------------------------------------------------
# Services
# ---------------------------------------------------------------------------


class ServiceError(OmarError):
    code = "SERVICE_ERROR"


class DuplicateServiceError(ServiceError):
    code = "DUPLICATE_SERVICE"


class ServiceNotFoundError(ServiceError):
    code = "SERVICE_NOT_FOUND"


class ServiceResolutionError(ServiceError):
    code = "SERVICE_RESOLUTION_FAILED"


class ServiceValidationError(ServiceError):
    code = "SERVICE_VALIDATION_FAILED"


# ---------------------------------------------------------------------------
# Dependencies
# ---------------------------------------------------------------------------


class DependencyError(OmarError):
    code = "DEPENDENCY_ERROR"


class MissingDependencyError(DependencyError):
    code = "MISSING_DEPENDENCY"


class CircularDependencyError(DependencyError):
    code = "CIRCULAR_DEPENDENCY"


class VersionConflictError(DependencyError):
    code = "VERSION_CONFLICT"


class DependencyResolutionError(DependencyError):
    code = "DEPENDENCY_RESOLUTION_FAILED"


# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------


class CoreError(OmarError):
    code = "CORE_ERROR"


class CoreStateError(CoreError):
    code = "CORE_STATE_ERROR"


class CoreInitializationError(CoreError):
    code = "CORE_INITIALIZATION_FAILED"


class CoreShutdownError(CoreError):
    code = "CORE_SHUTDOWN_FAILED"
