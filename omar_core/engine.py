"""Central Core Engine — bootstrap, lifecycle, coordination, diagnostics.

The engine wires the five components into one coherent system::

    CoreEngine
      ├── EventBus           (event coordination)
      ├── Config             (configuration, frozen + redacted)
      ├── ServiceRegistry    (service registration/resolution)
      ├── ModuleManager      (module lifecycle, isolation, history)
      │     └── DependencyManager (graph, plans, cycles, versions)
      └── HealthReport / diagnostics (observability)

Lifecycle: CREATED -> INITIALIZING -> RUNNING | DEGRADED ->
SHUTTING_DOWN -> STOPPED (and FAILED on critical startup failure).
Startup is idempotent while RUNNING/DEGRADED; a failed startup is
recoverable by calling :meth:`start` again.
"""

from __future__ import annotations

import time
from typing import Any, Mapping

from .config import Config
from .dependencies import ResolutionPlan
from .errors import (
    CoreInitializationError,
    CoreShutdownError,
    CoreStateError,
)
from .events import Event, EventBus
from .health import (
    HealthComponent,
    HealthReport,
    HealthStatus,
    worst_status,
)
from .lifecycle import (
    CORE_TRANSITIONS,
    CoreState,
    HistoryRecord,
    assert_core_transition,
)
from .logging import configure_logging, get_logger
from .manager import ModuleManager
from .module import Module, ModuleInfo, ModuleMetadata
from .registry import ServiceRegistry


class CoreEngine:
    """The central engine coordinating all core architecture components."""

    #: Core API version — modules declare compatibility via ``api_version``.
    API_VERSION = "1.0.0"

    def __init__(
        self,
        config: Config | Mapping[str, Any] | None = None,
        *,
        registry: ServiceRegistry | None = None,
        events: EventBus | None = None,
    ) -> None:
        if config is None:
            self._config = Config.load()
        elif isinstance(config, Config):
            self._config = config
        else:
            self._config = Config(overrides_guard(config))

        # Logging first so everything below can log consistently.
        configure_logging(self._config.get("core.log_level", "INFO"))
        self._logger = get_logger("engine")

        handler_limit = int(self._config.get("core.event_handler_limit", 100))
        self._events = events if events is not None else EventBus(
            handler_limit=handler_limit
        )
        self._registry = registry if registry is not None else ServiceRegistry(
            events=self._events,
            max_services=int(self._config.get("core.max_services", 5000)),
            logger=self._logger,
        )
        self._manager = ModuleManager(
            registry=self._registry,
            events=self._events,
            config=self._config,
            core_version=self.API_VERSION,
            logger=self._logger,
        )

        self._state = CoreState.CREATED
        self._created_at = time.time()
        self._state_since = self._created_at
        self._core_history: list[HistoryRecord] = []
        self._core_errors: list[dict[str, str]] = []
        self._timings: dict[str, float] = {}
        self._last_start_plan: ResolutionPlan | None = None
        self._events.emit(
            "core.created",
            {"api_version": self.API_VERSION},
            source="core",
        )

    # ------------------------------------------------------------------
    # State & history
    # ------------------------------------------------------------------
    @property
    def state(self) -> CoreState:
        return self._state

    @property
    def api_version(self) -> str:
        return self.API_VERSION

    @property
    def config(self) -> Config:
        return self._config

    @property
    def events(self) -> EventBus:
        return self._events

    @property
    def registry(self) -> ServiceRegistry:
        """The service registry (host-app / test access)."""
        return self._registry

    @property
    def modules(self) -> ModuleManager:
        """The module manager (host-app / test access)."""
        return self._manager

    @property
    def uptime(self) -> float:
        if self._state in (CoreState.RUNNING, CoreState.DEGRADED):
            return time.time() - self._state_since
        return 0.0

    def history(self, *, limit: int = 200) -> tuple[HistoryRecord, ...]:
        return tuple(self._core_history[-limit:])

    def _transition(self, target: CoreState, *, reason: str = "") -> None:
        previous = self._state
        assert_core_transition(previous, target)
        self._state = target
        self._state_since = time.time()
        self._core_history.append(
            HistoryRecord(
                entity="core",
                from_state=previous.value,
                to_state=target.value,
                timestamp=self._state_since,
                reason=reason,
            )
        )

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------
    def register_module(self, module: Module | type[Module]) -> ModuleMetadata:
        """Register a module (instance or class).  Validated immediately."""
        return self._manager.register(module)

    def discover(self, package_name: str, *, register: bool = True) -> tuple[ModuleMetadata, ...]:
        """Discover modules defined inside an importable package."""
        return self._manager.discover(package_name, register=register)

    def unregister_module(self, module_id: str) -> None:
        self._manager.unregister(module_id)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def plan(self, *, strict: bool = True) -> ResolutionPlan:
        """Compute (or inspect) the dependency resolution plan."""
        return self._manager.plan(strict=strict)

    def start(self) -> HealthReport:
        """Bootstrap the core: validate plan, initialize, activate.

        * Idempotent while RUNNING/DEGRADED (returns health, no re-init).
        * From CREATED/STOPPED/FAILED performs a full (re)start; modules
          in FAILED state from a previous run are retried.
        * Critical module failure rolls back everything started and
          raises :class:`CoreInitializationError`.
        """
        if self._state in (CoreState.RUNNING, CoreState.DEGRADED):
            return self.health()
        if self._state in (CoreState.INITIALIZING, CoreState.SHUTTING_DOWN):
            raise CoreStateError(
                f"Cannot start core while {self._state.value}",
                context={"state": self._state.value},
            )
        started = time.perf_counter()
        self._transition(CoreState.INITIALIZING, reason="start requested")
        self._events.emit(
            "core.initializing", {"api_version": self.API_VERSION}, source="core"
        )
        try:
            plan = self._manager.start()
        except Exception as exc:
            self._timings["last_start_ms"] = (time.perf_counter() - started) * 1000
            failure = CoreInitializationError(
                f"Core startup failed: {exc}",
                context={
                    "cause": type(exc).__name__,
                    "cause_code": getattr(exc, "code", ""),
                    "error": str(exc)[:500],
                    # Preserve the inner error's structured context so
                    # callers can diagnose without string parsing.
                    "cause_context": getattr(exc, "context", {}),
                },
            )
            self._record_core_error(failure)
            try:
                self._transition(CoreState.FAILED, reason=str(exc)[:200])
            except CoreStateError:  # pragma: no cover - defensive
                self._state = CoreState.FAILED
            self._events.emit(
                "core.failed",
                {"error": str(exc)[:300], "cause": type(exc).__name__},
                source="core",
            )
            raise failure from exc
        self._last_start_plan = plan
        self._timings["last_start_ms"] = (time.perf_counter() - started) * 1000

        failed = [
            info.id for info in self._manager.infos() if info.state.value == "FAILED"
        ]
        if failed:
            self._transition(CoreState.DEGRADED, reason=f"failed modules: {failed}")
            self._events.emit(
                "core.degraded",
                {"failed_modules": failed, "plan": list(plan.order)},
                source="core",
            )
        else:
            self._transition(CoreState.RUNNING, reason="all modules active")
            self._events.emit(
                "core.started",
                {"modules": list(plan.order), "plan_ms": self._timings["last_start_ms"]},
                source="core",
            )
        self._logger.info(
            "core started in %.1f ms (%d modules, state=%s)",
            self._timings["last_start_ms"],
            len(plan.order),
            self._state.value,
        )
        return self.health()

    def stop(self, reason: str = "shutdown") -> None:
        """Controlled shutdown.  Idempotent when CREATED or STOPPED.

        All modules are stopped even if some fail; failures are
        aggregated into :class:`CoreShutdownError` raised *after* the
        core has reached STOPPED (state stays consistent).
        """
        if self._state in (CoreState.CREATED, CoreState.STOPPED):
            if self._state is CoreState.CREATED:
                self._transition(CoreState.STOPPED, reason="stopped before start")
            return
        if self._state is CoreState.INITIALIZING:
            raise CoreStateError(
                "Cannot stop core while INITIALIZING",
                context={"state": self._state.value},
            )
        started = time.perf_counter()
        self._transition(CoreState.SHUTTING_DOWN, reason=reason)
        self._events.emit("core.stopping", {"reason": reason}, source="core")
        shutdown_error: Exception | None = None
        try:
            self._manager.stop(reason)
        except Exception as exc:  # noqa: BLE001 - surfaced below
            shutdown_error = exc
        self._timings["last_stop_ms"] = (time.perf_counter() - started) * 1000
        try:
            self._transition(CoreState.STOPPED, reason=reason)
        except CoreStateError:  # pragma: no cover - defensive
            self._state = CoreState.STOPPED
        self._events.emit(
            "core.stopped",
            {
                "reason": reason,
                "errors": 1 if shutdown_error else 0,
            },
            source="core",
        )
        if shutdown_error is not None:
            failure = CoreShutdownError(
                f"Core stopped but {shutdown_error}",
                context={
                    "cause": type(shutdown_error).__name__,
                    "cause_code": getattr(shutdown_error, "code", ""),
                    "error": str(shutdown_error)[:500],
                    "cause_context": getattr(shutdown_error, "context", {}),
                },
            )
            self._record_core_error(failure)
            raise failure from shutdown_error

    def restart(self, reason: str = "restart") -> HealthReport:
        """Stop (if needed) then start again."""
        if self._state not in (CoreState.CREATED, CoreState.STOPPED):
            self.stop(reason)
        return self.start()

    # ------------------------------------------------------------------
    # Module convenience API
    # ------------------------------------------------------------------
    def start_module(self, module_id: str) -> None:
        self._manager.start_module(module_id)

    def suspend_module(self, module_id: str, reason: str = "suspended") -> None:
        self._manager.suspend(module_id, reason)

    def resume_module(self, module_id: str) -> None:
        self._manager.resume(module_id)

    def module_state(self, module_id: str) -> Any:
        return self._manager.state(module_id)

    def module_info(self, module_id: str) -> ModuleInfo | None:
        return self._manager.info_of(module_id)

    def module_infos(self, **kwargs: Any) -> tuple[ModuleInfo, ...]:
        return self._manager.infos(**kwargs)

    def get_service(self, name: str, *, scope: str | None = None) -> Any:
        """Resolve a service through the registry."""
        return self._registry.resolve(name, scope=scope)

    def has_service(self, name: str) -> bool:
        return self._registry.has(name)

    # ------------------------------------------------------------------
    # Observability
    # ------------------------------------------------------------------
    def health(self) -> HealthReport:
        """Unified health: core + modules + services + dependencies."""
        components: list[HealthComponent] = []

        core_status = {
            CoreState.RUNNING: HealthStatus.OK,
            CoreState.DEGRADED: HealthStatus.DEGRADED,
            CoreState.CREATED: HealthStatus.UNKNOWN,
            CoreState.INITIALIZING: HealthStatus.DEGRADED,
            CoreState.FAILED: HealthStatus.FAILED,
            CoreState.SHUTTING_DOWN: HealthStatus.DEGRADED,
            CoreState.STOPPED: HealthStatus.STOPPED,
        }[self._state]
        components.append(
            HealthComponent(
                name="core",
                status=core_status,
                message=f"state={self._state.value}",
                details={
                    "api_version": self.API_VERSION,
                    "uptime": round(self.uptime, 3),
                    "state_since": self._state_since,
                },
            )
        )

        # Modules
        module_health = self._manager.module_health()
        module_statuses: list[HealthStatus] = []
        for info in self._manager.infos():
            mh = module_health.get(info.id)
            status = mh.status if mh else HealthStatus.UNKNOWN
            module_statuses.append(status)
            components.append(
                HealthComponent(
                    name=f"module.{info.id}",
                    status=status,
                    message=(mh.message if mh else info.state.value)[:300],
                    details={
                        "state": info.state.value,
                        "critical": info.critical,
                        "version": info.version,
                    },
                )
            )
        if module_statuses:
            components.append(
                HealthComponent(
                    name="modules",
                    status=worst_status(module_statuses),
                    message=f"{len(module_statuses)} module(s)",
                    details=self._manager.stats(),
                )
            )

        # Services
        svc_stats = self._registry.stats()
        svc_health = self._registry.health()
        failed_services = [
            n for n, d in svc_health.items() if d["state"] == "FAILED"
        ]
        svc_status = HealthStatus.DEGRADED if failed_services else HealthStatus.OK
        components.append(
            HealthComponent(
                name="services",
                status=svc_status,
                message=(
                    f"{len(failed_services)} failed service(s)"
                    if failed_services
                    else f"{svc_stats['total']} service(s)"
                ),
                details={
                    "total": svc_stats["total"],
                    "failed": failed_services[:10],
                    "by_lifetime": svc_stats["by_lifetime"],
                },
            )
        )

        # Dependencies
        dep_health = self._manager.dependencies.health()
        if dep_health["cycles"]:
            dep_status = HealthStatus.FAILED
        elif dep_health["last_plan_ok"] is False:
            dep_status = HealthStatus.DEGRADED
        else:
            dep_status = HealthStatus.OK
        components.append(
            HealthComponent(
                name="dependencies",
                status=dep_status,
                message=(
                    f"{dep_health['nodes']} node(s), "
                    f"{dep_health['edges']} edge(s)"
                ),
                details=dep_health,
            )
        )

        # Roll-up: FAILED modules/services mean the *core* absorbed a
        # failure (it is DEGRADED, not down).  Only the core itself
        # being FAILED makes the report FAILED.
        modules_rollup = (
            worst_status(module_statuses) if module_statuses else HealthStatus.OK
        )
        if modules_rollup is HealthStatus.FAILED:
            modules_rollup = HealthStatus.DEGRADED
        overall = worst_status(
            [core_status, modules_rollup, svc_status, dep_status]
        )
        if self._state is CoreState.FAILED:
            overall = HealthStatus.FAILED
        return HealthReport(status=overall, components=tuple(components))

    def diagnostics(self) -> dict[str, Any]:
        """Structured diagnostics snapshot (secrets redacted)."""
        plan = self._last_start_plan
        return {
            "state": self._state.value,
            "api_version": self.API_VERSION,
            "uptime": round(self.uptime, 3),
            "timings_ms": {k: round(v, 3) for k, v in self._timings.items()},
            "modules": {
                "count": self._manager.stats()["total"],
                "by_state": self._manager.stats()["by_state"],
                "started_order": list(self._manager.started_order()),
                "failed": [
                    {"id": i.id, "error": i.error[:200]}
                    for i in self._manager.infos()
                    if i.state.value == "FAILED"
                ],
            },
            "plan": list(plan.order) if plan else None,
            "plan_ok": plan.ok if plan else None,
            "services": self._registry.stats(),
            "events": self._events.stats,
            "event_handler_errors": list(self._events.handler_errors),
            "config": self._config.as_dict(redacted=True),
            "recent_core_errors": list(self._core_errors[-10:]),
            "history": [h.as_dict() for h in self._core_history[-20:]],
        }

    def _record_core_error(self, exc: BaseException) -> None:
        self._core_errors.append(
            {
                "code": getattr(exc, "code", type(exc).__name__),
                "message": str(exc)[:300],
                "timestamp": time.time(),
            }
        )


def overrides_guard(config: Mapping[str, Any]) -> Mapping[str, Any]:
    """Validate/normalise a raw mapping passed as engine config."""
    if not isinstance(config, Mapping):
        raise CoreStateError(
            f"config must be a mapping or Config, got {type(config).__name__}",
            context={"type": type(config).__name__},
        )
    return dict(config)
