"""Module contracts: metadata, dependency declarations, context and base class.

This module defines the *stable public interface* every AI OMAR Ω
subsystem implements.  Modules never touch the registry, the engine or
each other directly — they only see a :class:`ModuleContext`.  That is
the isolation boundary of the architecture.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, ClassVar, Mapping

from .errors import (
    IncompatibleModuleError,
    ModuleValidationError,
)
from .health import HealthStatus
from .lifecycle import ModuleState
from .versioning import Version, VersionConstraint

# ---------------------------------------------------------------------------
# Validation patterns and limits
# ---------------------------------------------------------------------------

MODULE_ID_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
# Capabilities are namespaced: ``namespace.path`` with optional
# ``:action`` suffix, e.g. ``market.data:ingest``.
CAPABILITY_RE = re.compile(
    r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*(:[a-z][a-z0-9_]*)?$"
)

MAX_ID_LENGTH = 128
MAX_NAME_LENGTH = 256
MAX_DEPENDENCIES = 512
MAX_CAPABILITIES = 256
MAX_TAGS = 64


class DependencyKind(str, Enum):
    MODULE = "module"
    SERVICE = "service"


@dataclass(frozen=True)
class DependencySpec:
    """A declared dependency of a module on a module or a service."""

    name: str
    kind: DependencyKind = DependencyKind.MODULE
    version: str | None = None  # version constraint (module kind only)
    required: bool = True
    reason: str = ""
    constraint: VersionConstraint = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        # Normalise kind (accepts plain strings).
        if isinstance(self.kind, str) and not isinstance(self.kind, DependencyKind):
            try:
                object.__setattr__(self, "kind", DependencyKind(self.kind.lower()))
            except ValueError:
                raise ModuleValidationError(
                    f"Unknown dependency kind {self.kind!r} for {self.name!r}",
                    context={"dependency": self.name, "kind": str(self.kind)},
                ) from None
        if not isinstance(self.name, str) or not self.name:
            raise ModuleValidationError(
                "Dependency name must be a non-empty string",
                context={"dependency": repr(self.name)},
            )
        if len(self.name) > MAX_ID_LENGTH or not MODULE_ID_RE.match(self.name):
            raise ModuleValidationError(
                f"Invalid dependency name {self.name!r} "
                "(expected dotted lowercase identifier)",
                context={"dependency": self.name},
            )
        if self.version is not None:
            if self.kind is not DependencyKind.MODULE:
                raise ModuleValidationError(
                    f"Version constraints are only valid for module dependencies "
                    f"({self.name!r} is a service dependency)",
                    context={"dependency": self.name, "kind": self.kind.value},
                )
            # Raises DependencyResolutionError on malformed input.
            constraint = VersionConstraint.parse(self.version)
        else:
            constraint = VersionConstraint.parse("*")
        object.__setattr__(self, "constraint", constraint)

    @property
    def key(self) -> tuple[str, str]:
        return (self.kind.value, self.name)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind.value,
            "version": self.version,
            "required": self.required,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ModuleMetadata:
    """Validated, immutable description of a module."""

    id: str
    name: str
    version: str
    api_version: str = ">=1.0,<2.0"
    description: str = ""
    critical: bool = False
    dependencies: tuple[DependencySpec, ...] = ()
    capabilities: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        # Accept lists from authors; normalise to tuples.
        object.__setattr__(
            self, "dependencies", tuple(self.dependencies or ())
        )
        object.__setattr__(self, "capabilities", tuple(self.capabilities or ()))
        object.__setattr__(self, "tags", tuple(self.tags or ()))

    # -- parsed views -----------------------------------------------------
    @property
    def parsed_version(self) -> Version:
        return Version.parse(self.version)

    @property
    def api_constraint(self) -> VersionConstraint:
        return VersionConstraint.parse(self.api_version)

    # -- validation -------------------------------------------------------
    def validate(self, core_api_version: str | Version) -> None:
        """Validate metadata shape and core API compatibility.

        Raises :class:`ModuleValidationError` for malformed metadata and
        :class:`IncompatibleModuleError` when the module declares an API
        range that does not include the running core.
        """
        if not isinstance(self.id, str) or len(self.id) > MAX_ID_LENGTH or not MODULE_ID_RE.match(self.id):
            raise ModuleValidationError(
                f"Invalid module id {self.id!r} "
                "(dotted lowercase identifier, max "
                f"{MAX_ID_LENGTH} chars)",
                context={"module": str(self.id)},
            )
        if not isinstance(self.name, str) or not self.name.strip() or len(self.name) > MAX_NAME_LENGTH:
            raise ModuleValidationError(
                f"Module {self.id}: name must be a non-empty string "
                f"(max {MAX_NAME_LENGTH} chars)",
                context={"module": self.id},
            )
        try:
            self.parsed_version
        except Exception as exc:
            raise ModuleValidationError(
                f"Module {self.id}: invalid version {self.version!r}: {exc}",
                context={"module": self.id, "version": str(self.version)},
            ) from exc

        # Core API compatibility.
        try:
            constraint = self.api_constraint
        except Exception as exc:
            raise ModuleValidationError(
                f"Module {self.id}: invalid api_version constraint "
                f"{self.api_version!r}: {exc}",
                context={"module": self.id, "api_version": str(self.api_version)},
            ) from exc
        core = (
            core_api_version
            if isinstance(core_api_version, Version)
            else Version.parse(str(core_api_version))
        )
        if not constraint.satisfies(core):
            raise IncompatibleModuleError(
                f"Module {self.id} requires core API {self.api_version!r} "
                f"but running core is {core}",
                context={
                    "module": self.id,
                    "required": str(self.api_version),
                    "core_version": str(core),
                },
            )

        if len(self.dependencies) > MAX_DEPENDENCIES:
            raise ModuleValidationError(
                f"Module {self.id}: too many dependencies "
                f"({len(self.dependencies)} > {MAX_DEPENDENCIES})",
                context={"module": self.id},
            )
        seen: set[tuple[str, str]] = set()
        for dep in self.dependencies:
            if not isinstance(dep, DependencySpec):
                raise ModuleValidationError(
                    f"Module {self.id}: dependencies must be DependencySpec "
                    f"entries, got {type(dep).__name__}",
                    context={"module": self.id},
                )
            if dep.key in seen:
                raise ModuleValidationError(
                    f"Module {self.id}: duplicate dependency "
                    f"{dep.kind.value}:{dep.name}",
                    context={"module": self.id, "dependency": dep.name},
                )
            seen.add(dep.key)
            if dep.kind is DependencyKind.MODULE and dep.name == self.id:
                raise ModuleValidationError(
                    f"Module {self.id}: module cannot depend on itself",
                    context={"module": self.id},
                )

        if len(self.capabilities) > MAX_CAPABILITIES:
            raise ModuleValidationError(
                f"Module {self.id}: too many capabilities",
                context={"module": self.id},
            )
        caps_seen: set[str] = set()
        for cap in self.capabilities:
            if not isinstance(cap, str) or not CAPABILITY_RE.match(cap):
                raise ModuleValidationError(
                    f"Module {self.id}: invalid capability {cap!r}",
                    context={"module": self.id, "capability": str(cap)},
                )
            if cap in caps_seen:
                raise ModuleValidationError(
                    f"Module {self.id}: duplicate capability {cap!r}",
                    context={"module": self.id, "capability": cap},
                )
            caps_seen.add(cap)

        if len(self.tags) > MAX_TAGS:
            raise ModuleValidationError(
                f"Module {self.id}: too many tags", context={"module": self.id}
            )
        for tag in self.tags:
            if not isinstance(tag, str) or not tag.strip():
                raise ModuleValidationError(
                    f"Module {self.id}: invalid tag {tag!r}",
                    context={"module": self.id},
                )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "api_version": self.api_version,
            "description": self.description,
            "critical": self.critical,
            "dependencies": [d.as_dict() for d in self.dependencies],
            "capabilities": list(self.capabilities),
            "tags": list(self.tags),
        }


@dataclass(frozen=True)
class ModuleHealth:
    """Health reported by a module's ``health()`` hook."""

    status: HealthStatus = HealthStatus.OK
    message: str = ""
    details: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModuleInfo:
    """Safe snapshot of a module — metadata + runtime state, no instance."""

    id: str
    name: str
    version: str
    critical: bool
    state: ModuleState
    capabilities: tuple[str, ...]
    dependencies: tuple[DependencySpec, ...]
    error: str = ""

    @classmethod
    def from_metadata(cls, meta: "ModuleMetadata", state: ModuleState, error: str = "") -> "ModuleInfo":
        return cls(
            id=meta.id,
            name=meta.name,
            version=meta.version,
            critical=meta.critical,
            state=state,
            capabilities=meta.capabilities,
            dependencies=meta.dependencies,
            error=error,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "critical": self.critical,
            "state": self.state.value,
            "capabilities": list(self.capabilities),
            "dependencies": [d.as_dict() for d in self.dependencies],
            "error": self.error,
        }


# ---------------------------------------------------------------------------
# Context + base class
# ---------------------------------------------------------------------------


class ModuleContext(ABC):
    """The only surface a module may use to interact with the core.

    Provides scoped service resolution/registration, event access, a
    read-only configuration subtree, logging and read-only views of
    other modules.  It deliberately does **not** expose the engine, the
    raw registry or other modules' instances.
    """

    @property
    @abstractmethod
    def module_id(self) -> str:
        """Id of the module owning this context."""

    @property
    @abstractmethod
    def config(self) -> Mapping[str, Any]:
        """Read-only configuration subtree for this module."""

    @property
    @abstractmethod
    def log(self) -> Any:
        """Logger bound to this module."""

    @property
    @abstractmethod
    def core_version(self) -> str:
        """Version of the running core engine."""

    @abstractmethod
    def resolve(self, service: str) -> Any:
        """Resolve a service (raises if missing/failed)."""

    @abstractmethod
    def try_resolve(self, service: str) -> Any | None:
        """Resolve a service, returning ``None`` when unavailable."""

    @abstractmethod
    def has_service(self, service: str) -> bool:
        """Whether a service is registered and resolvable."""

    @abstractmethod
    def register(
        self,
        name: str,
        factory: Callable[..., Any],
        *,
        lifetime: Any = None,
        interface: type | tuple[type, ...] | None = None,
        depends_on: tuple[str, ...] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        """Register a service owned by this module."""

    @abstractmethod
    def emit(self, topic: str, payload: Mapping[str, Any] | None = None) -> Any:
        """Publish an event on the core event bus."""

    @abstractmethod
    def subscribe(self, topic: str, handler: Callable[[Any], None]) -> Callable[[], None]:
        """Subscribe to an event topic; returns an unsubscribe callable."""

    @abstractmethod
    def module_state(self, module_id: str) -> ModuleState | None:
        """Read-only lifecycle state of another module."""

    @abstractmethod
    def module_info(self, module_id: str) -> ModuleInfo | None:
        """Read-only snapshot of another module (never its instance)."""


class Module(ABC):
    """Base class for all AI OMAR Ω modules.

    Lifecycle hooks (all optional except ``initialize``):

    * ``initialize(context)`` — acquire resources, register services.
    * ``activate()`` — begin serving (called right before ACTIVE).
    * ``suspend(reason)`` / ``resume()`` — pause and continue serving.
    * ``shutdown(reason)`` — release resources (always best effort).

    Re-entry contract: after a module reaches STOPPED or FAILED the
    manager may call ``initialize`` again on the *same instance*
    (restart/recovery), so hooks must be re-entrant.
    """

    #: Subclasses normally set a ClassVar; a metadata *property* also works.
    metadata: ClassVar[ModuleMetadata]

    @abstractmethod
    def initialize(self, context: ModuleContext) -> None:
        """Set up the module.  Must be re-entrant across restarts."""

    def activate(self) -> None:
        """Begin serving.  Called after initialize succeeds."""

    def suspend(self, reason: str) -> None:
        """Stop serving temporarily (resources stay allocated)."""

    def resume(self) -> None:
        """Resume serving after suspend."""

    def shutdown(self, reason: str) -> None:
        """Release resources.  Failures are recorded, never hidden."""

    def health(self) -> ModuleHealth:
        """Report module health (default: OK)."""
        return ModuleHealth(status=HealthStatus.OK)


def get_module_metadata(obj: Module | type[Module]) -> ModuleMetadata:
    """Extract and type-check ``metadata`` from an instance or class."""
    meta = getattr(obj, "metadata", None)
    if isinstance(meta, property):
        meta = meta.__get__(obj)  # type: ignore[misc]
    if not isinstance(meta, ModuleMetadata):
        raise ModuleValidationError(
            f"{getattr(obj, '__name__', obj)!r} has no valid ModuleMetadata "
            f"(got {type(meta).__name__})",
            context={"module": getattr(obj, "__name__", repr(obj))},
        )
    return meta
