"""Live implementation of :class:`omar_core.module.ModuleContext`.

The context is the *only* object a module holds during its lifecycle.
It funnels every interaction through the registry, the event bus, the
read-only configuration subtree and a narrow read-only module view —
this is what enforces module isolation boundaries.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Mapping, Protocol

from .config import FrozenDict
from .errors import ServiceValidationError
from .events import Event, EventBus
from .lifecycle import ModuleState
from .module import (
    DependencySpec,
    ModuleContext,
    ModuleInfo,
    ModuleMetadata,
)
from .registry import ServiceLifetime, ServiceRegistry


class ModuleView(Protocol):
    """Read-only view of the module catalogue (implemented by the manager)."""

    def state_of(self, module_id: str) -> ModuleState | None: ...

    def info_of(self, module_id: str) -> ModuleInfo | None: ...


class LiveModuleContext(ModuleContext):
    """Concrete per-module context wired to the core's infrastructure."""

    __slots__ = (
        "_module_id",
        "_metadata",
        "_registry",
        "_events",
        "_config",
        "_logger",
        "_view",
        "_core_version",
        "_scope_id",
    )

    def __init__(
        self,
        *,
        module_id: str,
        metadata: ModuleMetadata,
        registry: ServiceRegistry,
        events: EventBus,
        config: FrozenDict | Mapping[str, Any],
        logger: logging.Logger,
        view: ModuleView,
        core_version: str,
        scope_id: str,
    ) -> None:
        self._module_id = module_id
        self._metadata = metadata
        self._registry = registry
        self._events = events
        self._config = config if isinstance(config, FrozenDict) else FrozenDict(dict(config))
        self._logger = logger
        self._view = view
        self._core_version = core_version
        self._scope_id = scope_id

    # -- identity ---------------------------------------------------------
    @property
    def module_id(self) -> str:
        return self._module_id

    @property
    def metadata(self) -> ModuleMetadata:
        """This module's own metadata (read-only)."""
        return self._metadata

    @property
    def scope_id(self) -> str:
        """Service scope id owned by this module."""
        return self._scope_id

    @property
    def config(self) -> FrozenDict:
        return self._config

    @property
    def log(self) -> logging.Logger:
        return self._logger

    @property
    def core_version(self) -> str:
        return self._core_version

    # -- services ---------------------------------------------------------
    def resolve(self, service: str) -> Any:
        return self._registry.resolve(service, scope=self._scope_id)

    def try_resolve(self, service: str) -> Any | None:
        return self._registry.try_resolve(service, scope=self._scope_id)

    def has_service(self, service: str) -> bool:
        return self._registry.has(service)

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
        if lifetime is None:
            lifetime = ServiceLifetime.SINGLETON
        if not isinstance(lifetime, ServiceLifetime):
            lifetime = ServiceLifetime(str(lifetime).upper())
        # Ownership is forced to this module — a module can never
        # register services on behalf of another owner.
        self._registry.register(
            name,
            factory,
            lifetime=lifetime,
            owner=self._module_id,
            interface=interface,
            depends_on=tuple(depends_on),
            metadata=metadata,
        )

    # -- events -----------------------------------------------------------
    def emit(self, topic: str, payload: Mapping[str, Any] | None = None) -> Event:
        if not isinstance(topic, str) or not topic:
            raise ServiceValidationError(
                "event topic must be a non-empty string",
                context={"module": self._module_id, "topic": repr(topic)},
            )
        data = dict(payload or {})
        data.setdefault("module", self._module_id)
        return self._events.emit(topic, data, source=self._module_id)

    def subscribe(
        self, topic: str, handler: Callable[[Event], None]
    ) -> Callable[[], None]:
        return self._events.subscribe(topic, handler)

    # -- module views -----------------------------------------------------
    def module_state(self, module_id: str) -> ModuleState | None:
        return self._view.state_of(module_id)

    def module_info(self, module_id: str) -> ModuleInfo | None:
        return self._view.info_of(module_id)
