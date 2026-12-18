"""Centralised Service Registry.

Responsibilities: registration, discovery, resolution, metadata,
lifetimes (singleton / scoped / transient), ownership, interface
validation, availability checks, duplicate protection, safe removal
with resource cleanup, dependency validation and health reporting.

Design notes
------------
* Creation is **lazy**: factories run on first resolve so registration
  order never matters (service dependencies are resolved recursively at
  resolve time with cycle detection).
* ``core.`` prefixed names are reserved — only the ``core`` owner may
  register them (unauthorised registration protection).
* Removal is deterministic: the entry is dropped *first* (no new
  resolves), then cleanup hooks run; cleanup failures are reported but
  never leave a half-removed entry behind.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping

from .errors import (
    DuplicateServiceError,
    ServiceError,
    ServiceNotFoundError,
    ServiceResolutionError,
    ServiceValidationError,
)
from .events import EventBus
from .redaction import redact

SERVICE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
MAX_SERVICE_NAME_LENGTH = 128
RESERVED_PREFIX = "core."
MAX_DEPENDS_ON = 64


class ServiceLifetime(str, Enum):
    """Service lifetimes with well-defined semantics in this architecture.

    * ``SINGLETON`` — one instance per registry, shared by all resolvers.
    * ``SCOPED``    — one instance per scope; the module manager opens a
                      scope per module and disposes it on module stop.
    * ``TRANSIENT`` — a fresh instance on every resolve.
    """

    SINGLETON = "SINGLETON"
    SCOPED = "SCOPED"
    TRANSIENT = "TRANSIENT"


class ServiceState(str, Enum):
    REGISTERED = "REGISTERED"
    CREATING = "CREATING"
    AVAILABLE = "AVAILABLE"
    FAILED = "FAILED"
    DISPOSED = "DISPOSED"


@dataclass
class _ServiceEntry:
    name: str
    factory: Callable[..., Any]
    lifetime: ServiceLifetime
    owner: str
    interface: tuple[type, ...] | None
    depends_on: tuple[str, ...]
    metadata: Mapping[str, Any]
    state: ServiceState = ServiceState.REGISTERED
    singleton: Any = None
    scoped: dict[str, Any] = field(default_factory=dict)
    failed_scopes: set[str] = field(default_factory=set)
    error: str = ""
    registered_at: float = field(default_factory=time.time)
    resolve_count: int = 0
    creating: bool = False

    def describe(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "lifetime": self.lifetime.value,
            "owner": self.owner,
            "interface": ", ".join(c.__name__ for c in self.interface)
            if self.interface
            else None,
            "depends_on": list(self.depends_on),
            "state": self.state.value,
            "error": self.error,
            "resolve_count": self.resolve_count,
            "registered_at": self.registered_at,
            "metadata": redact(dict(self.metadata)),
        }


def _validate_service_name(name: str) -> None:
    if (
        not isinstance(name, str)
        or len(name) > MAX_SERVICE_NAME_LENGTH
        or not SERVICE_NAME_RE.match(name)
    ):
        raise ServiceValidationError(
            f"Invalid service name {name!r} (dotted lowercase identifier, "
            f"max {MAX_SERVICE_NAME_LENGTH} chars)",
            context={"service": str(name)},
        )


def _dispose_instance(instance: Any) -> None:
    """Best-effort cleanup hook invocation (``close`` then ``shutdown``)."""
    for hook in ("close", "shutdown"):
        fn = getattr(instance, hook, None)
        if callable(fn):
            fn()
            return


class ServiceRegistry:
    """Thread-safe service registration and resolution."""

    def __init__(
        self,
        *,
        events: EventBus | None = None,
        require_owner: bool = True,
        max_services: int = 5000,
        logger: Any = None,
    ) -> None:
        self._events = events
        self._require_owner = require_owner
        self._max_services = max_services
        self._logger = logger
        self._lock = threading.RLock()
        self._services: dict[str, _ServiceEntry] = {}
        self._scopes: set[str] = set()
        self._resolve_stack: list[str] = []
        self._stats = {"registered": 0, "resolved": 0, "removed": 0, "failures": 0}

    # -- registration -----------------------------------------------------
    def register(
        self,
        name: str,
        factory: Callable[..., Any],
        *,
        lifetime: ServiceLifetime | str = ServiceLifetime.SINGLETON,
        owner: str = "core",
        interface: type | tuple[type, ...] | None = None,
        depends_on: tuple[str, ...] | list[str] = (),
        metadata: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> dict[str, Any]:
        """Register a service.  Raises on duplicates unless ``replace=True``."""
        _validate_service_name(name)
        if not callable(factory):
            raise ServiceValidationError(
                f"Factory for service {name!r} must be callable",
                context={"service": name},
            )
        if isinstance(lifetime, str):
            try:
                lifetime = ServiceLifetime(lifetime.upper())
            except ValueError:
                raise ServiceValidationError(
                    f"Unknown service lifetime {lifetime!r} for {name!r}",
                    context={"service": name, "lifetime": str(lifetime)},
                ) from None
        if self._require_owner and (not isinstance(owner, str) or not owner.strip()):
            raise ServiceValidationError(
                f"Service {name!r} must declare a non-empty owner",
                context={"service": name},
            )
        if name.startswith(RESERVED_PREFIX) and owner != "core":
            raise ServiceValidationError(
                f"Service name {name!r} is reserved for the core; "
                f"owner {owner!r} may not register it",
                context={"service": name, "owner": owner},
            )
        if interface is not None:
            interfaces = interface if isinstance(interface, tuple) else (interface,)
            for itf in interfaces:
                if not isinstance(itf, type):
                    raise ServiceValidationError(
                        f"Interface for service {name!r} must be a class",
                        context={"service": name, "interface": repr(itf)},
                    )
            iface: tuple[type, ...] | None = interfaces
        else:
            iface = None
        deps = tuple(depends_on or ())
        if len(deps) > MAX_DEPENDS_ON:
            raise ServiceValidationError(
                f"Service {name!r}: too many depends_on entries",
                context={"service": name},
            )
        for dep in deps:
            _validate_service_name(dep)
            if dep == name:
                raise ServiceValidationError(
                    f"Service {name!r} cannot depend on itself",
                    context={"service": name},
                )

        with self._lock:
            existing = self._services.get(name)
            if existing is not None and not replace:
                raise DuplicateServiceError(
                    f"Service {name!r} already registered by owner "
                    f"{existing.owner!r}",
                    context={
                        "service": name,
                        "owner": owner,
                        "existing_owner": existing.owner,
                        "existing_lifetime": existing.lifetime.value,
                    },
                )
            if len(self._services) >= self._max_services and existing is None:
                raise ServiceError(
                    f"Service limit reached ({self._max_services})",
                    code="SERVICE_LIMIT",
                    context={"service": name, "limit": self._max_services},
                )
            replaced = existing is not None
            if replaced:
                # Explicit replacement: dispose old instance first.
                self._dispose_entry_locked(existing)
                self._stats["removed"] += 1
            entry = _ServiceEntry(
                name=name,
                factory=factory,
                lifetime=lifetime,
                owner=owner,
                interface=iface,
                depends_on=deps,
                metadata=dict(metadata or {}),
            )
            self._services[name] = entry
            self._stats["registered"] += 1
        self._emit(
            "service.registered",
            {
                "service": name,
                "owner": owner,
                "lifetime": entry.lifetime.value,
                "replaced": replaced,
            },
            source=owner,
        )
        return entry.describe()

    # -- resolution -------------------------------------------------------
    def resolve(self, name: str, *, scope: str | None = None) -> Any:
        """Resolve a service instance (creates it on first use).

        Declared ``depends_on`` services are resolved first; circular
        service dependencies raise :class:`ServiceResolutionError`.
        """
        _validate_service_name(name)
        with self._lock:
            if name in self._resolve_stack:
                cycle = self._resolve_stack[self._resolve_stack.index(name) :] + [name]
                raise ServiceResolutionError(
                    "Circular service dependency: " + " -> ".join(cycle),
                    context={"service": name, "cycle": cycle},
                )
            entry = self._services.get(name)
            if entry is None:
                available = sorted(self._services)[:10]
                raise ServiceNotFoundError(
                    f"Service {name!r} is not registered",
                    context={"service": name, "available_sample": available},
                )
            self._resolve_stack.append(name)
            try:
                for dep in entry.depends_on:
                    self.resolve(dep, scope=scope)
                return self._resolve_locked(entry, scope=scope)
            finally:
                self._resolve_stack.pop()

    def _resolve_locked(self, entry: _ServiceEntry, *, scope: str | None) -> Any:
        name = entry.name
        entry.resolve_count += 1
        self._stats["resolved"] += 1

        if entry.lifetime is ServiceLifetime.TRANSIENT:
            # No cached state: failures never poison the entry.
            return self._create(entry, scope=None, track_state=False)

        if entry.lifetime is ServiceLifetime.SINGLETON:
            if entry.state is ServiceState.AVAILABLE:
                return entry.singleton
            if entry.state is ServiceState.FAILED:
                raise ServiceResolutionError(
                    f"Service {name!r} previously failed to initialize",
                    context={
                        "service": name,
                        "owner": entry.owner,
                        "error": entry.error[:300],
                    },
                )
            try:
                instance = self._create(entry, scope=None, track_state=True)
            except ServiceResolutionError:
                raise
            entry.singleton = instance
            entry.state = ServiceState.AVAILABLE
            entry.error = ""
            return instance

        # SCOPED
        if scope is None:
            raise ServiceResolutionError(
                f"Scoped service {name!r} requires a scope id",
                context={"service": name, "lifetime": entry.lifetime.value},
            )
        if scope not in self._scopes:
            raise ServiceNotFoundError(
                f"Scope {scope!r} does not exist",
                context={"service": name, "scope": scope},
            )
        if scope in entry.scoped:
            return entry.scoped[scope]
        if scope in entry.failed_scopes:
            raise ServiceResolutionError(
                f"Scoped service {name!r} failed in scope {scope!r}",
                context={
                    "service": name,
                    "scope": scope,
                    "error": entry.error[:300],
                },
            )
        try:
            instance = self._create(entry, scope=scope, track_state=False)
        except ServiceResolutionError:
            entry.failed_scopes.add(scope)
            raise
        entry.scoped[scope] = instance
        if entry.state is not ServiceState.AVAILABLE:
            entry.state = ServiceState.AVAILABLE
        return instance

    def _create(
        self, entry: _ServiceEntry, *, scope: str | None, track_state: bool
    ) -> Any:
        if entry.creating:
            raise ServiceResolutionError(
                f"Re-entrant creation of service {entry.name!r}",
                context={"service": entry.name},
            )
        entry.creating = True
        try:
            instance = entry.factory()
            if entry.interface is not None and not isinstance(
                instance, entry.interface
            ):
                names = ", ".join(c.__name__ for c in entry.interface)
                raise ServiceValidationError(
                    f"Service {entry.name!r} factory returned "
                    f"{type(instance).__name__}, expected {names}",
                    context={
                        "service": entry.name,
                        "returned": type(instance).__name__,
                        "interface": names,
                    },
                )
            return instance
        except Exception as exc:
            self._stats["failures"] += 1
            if track_state:
                entry.state = ServiceState.FAILED
                entry.error = f"{type(exc).__name__}: {exc}"
            elif scope is not None:
                entry.error = f"scope:{scope}: {type(exc).__name__}: {exc}"
            if isinstance(exc, ServiceResolutionError | ServiceValidationError):
                raise
            raise ServiceResolutionError(
                f"Failed to create service {entry.name!r}: {exc}",
                context={
                    "service": entry.name,
                    "owner": entry.owner,
                    "scope": scope,
                    "cause": type(exc).__name__,
                },
            ) from exc
        finally:
            entry.creating = False

    def try_resolve(self, name: str, *, scope: str | None = None) -> Any | None:
        try:
            return self.resolve(name, scope=scope)
        except ServiceError:
            return None

    # -- queries ----------------------------------------------------------
    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._services

    def is_available(self, name: str) -> bool:
        """Registered and not in a failed state (lazy entries count as available)."""
        with self._lock:
            entry = self._services.get(name)
            if entry is None:
                return False
            if entry.state is ServiceState.FAILED:
                return False
            if (
                entry.lifetime is ServiceLifetime.SCOPED
                and entry.state is ServiceState.AVAILABLE
                and not entry.scoped
            ):
                return False
            return entry.state in (ServiceState.REGISTERED, ServiceState.AVAILABLE)

    def describe(self, name: str) -> dict[str, Any]:
        with self._lock:
            entry = self._services.get(name)
            if entry is None:
                raise ServiceNotFoundError(
                    f"Service {name!r} is not registered",
                    context={"service": name},
                )
            return entry.describe()

    def names(self, *, owner: str | None = None) -> tuple[str, ...]:
        with self._lock:
            if owner is None:
                return tuple(sorted(self._services))
            return tuple(
                sorted(n for n, e in self._services.items() if e.owner == owner)
            )

    def missing_dependencies(self, name: str) -> tuple[str, ...]:
        """Declared ``depends_on`` entries that are not registered."""
        with self._lock:
            entry = self._services.get(name)
            if entry is None:
                raise ServiceNotFoundError(
                    f"Service {name!r} is not registered", context={"service": name}
                )
            return tuple(d for d in entry.depends_on if d not in self._services)

    # -- scopes -----------------------------------------------------------
    def create_scope(self, scope_id: str) -> None:
        if not isinstance(scope_id, str) or not scope_id:
            raise ServiceValidationError(
                "scope_id must be a non-empty string", context={"scope": scope_id}
            )
        with self._lock:
            self._scopes.add(scope_id)

    def dispose_scope(self, scope_id: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Dispose all scoped instances of a scope.

        Returns ``(removed_service_names, error_messages)``.  Cleanup
        failures are reported, never raised, so callers can finish
        deterministic teardown and decide how to surface the errors.
        """
        removed: list[str] = []
        errors: list[str] = []
        with self._lock:
            for entry in self._services.values():
                if entry.lifetime is not ServiceLifetime.SCOPED:
                    continue
                if scope_id not in entry.scoped:
                    continue
                instance = entry.scoped.pop(scope_id)
                try:
                    _dispose_instance(instance)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{entry.name}: {type(exc).__name__}: {exc}")
                removed.append(entry.name)
                entry.failed_scopes.discard(scope_id)
                if not entry.scoped and entry.state is ServiceState.AVAILABLE:
                    entry.state = ServiceState.REGISTERED
            self._scopes.discard(scope_id)
        if removed:
            self._emit(
                "service.scope_disposed",
                {"scope": scope_id, "services": sorted(removed)},
            )
        return tuple(sorted(removed)), tuple(errors)

    def has_scope(self, scope_id: str) -> bool:
        with self._lock:
            return scope_id in self._scopes

    # -- removal ----------------------------------------------------------
    def remove(self, name: str, *, dispose: bool = True) -> dict[str, Any]:
        """Remove a service.

        The entry is unregistered first (subsequent resolves fail fast),
        then cleanup hooks run.  Cleanup failures raise
        :class:`ServiceError` *after* removal so the registry is never
        left inconsistent.
        """
        with self._lock:
            entry = self._services.get(name)
            if entry is None:
                raise ServiceNotFoundError(
                    f"Service {name!r} is not registered",
                    context={"service": name},
                )
            descriptor = entry.describe()
            del self._services[name]
            self._stats["removed"] += 1
            owner = entry.owner
            cleanup_errors: list[str] = []
            if dispose:
                instances: list[Any] = []
                if entry.singleton is not None:
                    instances.append(entry.singleton)
                instances.extend(entry.scoped.values())
                for instance in instances:
                    try:
                        _dispose_instance(instance)
                    except Exception as exc:  # noqa: BLE001
                        cleanup_errors.append(f"{type(exc).__name__}: {exc}")
        self._emit(
            "service.removed",
            {
                "service": name,
                "owner": owner,
                "cleanup_errors": len(cleanup_errors),
            },
            source=owner,
        )
        if cleanup_errors:
            raise ServiceError(
                f"Service {name!r} removed but cleanup failed: "
                + "; ".join(cleanup_errors),
                code="SERVICE_CLEANUP_FAILED",
                context={"service": name, "errors": cleanup_errors},
            )
        return descriptor

    def remove_owner(
        self, owner: str, *, raise_on_error: bool = False
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Remove every service owned by ``owner`` (module teardown).

        Returns ``(removed_names, error_messages)``.  Errors are
        collected; raise only when ``raise_on_error=True``.
        """
        removed: list[str] = []
        errors: list[str] = []
        with self._lock:
            targets = [n for n, e in self._services.items() if e.owner == owner]
        for name in sorted(targets):
            try:
                self.remove(name)
                removed.append(name)
            except ServiceNotFoundError:
                continue
            except ServiceError as exc:
                errors.append(str(exc))
        if errors and raise_on_error:
            raise ServiceError(
                f"Failed to remove {len(errors)} service(s) owned by {owner!r}",
                code="SERVICE_CLEANUP_FAILED",
                context={"owner": owner, "errors": errors},
            )
        return tuple(removed), tuple(errors)

    # -- health / stats ---------------------------------------------------
    def health(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                name: entry.describe()
                for name, entry in sorted(self._services.items())
            }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            by_lifetime: dict[str, int] = {lt.value: 0 for lt in ServiceLifetime}
            by_owner: dict[str, int] = {}
            for entry in self._services.values():
                by_lifetime[entry.lifetime.value] += 1
                by_owner[entry.owner] = by_owner.get(entry.owner, 0) + 1
            return {
                "total": len(self._services),
                "scopes": len(self._scopes),
                "by_lifetime": by_lifetime,
                "by_owner": dict(sorted(by_owner.items())),
                **self._stats,
            }

    def _dispose_entry_locked(self, entry: _ServiceEntry) -> None:
        errors: list[str] = []
        instances = [entry.singleton] if entry.singleton is not None else []
        instances.extend(entry.scoped.values())
        for instance in instances:
            try:
                _dispose_instance(instance)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{type(exc).__name__}: {exc}")
        entry.state = ServiceState.DISPOSED
        entry.singleton = None
        entry.scoped.clear()
        if errors and self._logger is not None:
            self._logger.warning(
                "service %s replacement cleanup errors: %s",
                entry.name,
                "; ".join(errors),
            )

    def _emit(
        self, topic: str, payload: Mapping[str, Any], *, source: str = "core"
    ) -> None:
        if self._events is not None:
            self._events.emit(topic, payload, source=source)
