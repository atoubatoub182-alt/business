"""Module Manager: discovery, registration, lifecycle, failure isolation.

Consumes :class:`~omar_core.dependenciest.DependencyManager` plans,
drives modules through validated state transitions, opens/disposes
service scopes, isolates failures (optional vs critical) and records a
full execution history.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
import time
from dataclasses import dataclass, field
from typing import Any

from .config import Config
from .context import LiveModuleContext
from .dependencies import DependencyManager, ResolutionPlan
from .errors import (
    DependencyError,
    DuplicateModuleError,
    InvalidTransitionError,
    MissingDependencyError,
    ModuleError,
    ModuleInitializationError,
    ModuleNotFoundError,
    ModuleShutdownError,
    ModuleValidationError,
    OmarError,
    VersionConflictError,
)
from .events import EventBus
from .health import HealthStatus
from .lifecycle import (
    HistoryRecord,
    ModuleState,
    assert_module_transition,
)
from .logging import ModuleLoggerAdapter, get_logger
from .module import (
    DependencyKind,
    Module,
    ModuleHealth,
    ModuleInfo,
    ModuleMetadata,
    get_module_metadata,
)
from .registry import ServiceRegistry

_NEEDS_STOP = (
    ModuleState.INITIALIZING,
    ModuleState.ACTIVE,
    ModuleState.SUSPENDED,
)


@dataclass
class _ModuleRecord:
    instance: Module
    metadata: ModuleMetadata
    state: ModuleState = ModuleState.DISCOVERED
    error: str = ""
    context: LiveModuleContext | None = None
    scope_id: str | None = None
    fail_run: int = 0
    last_exception: BaseException | None = None
    started_at: float = 0.0
    transitions: int = 0


class ModuleManager:
    """Orchestrates the full module lifecycle for one core engine."""

    def __init__(
        self,
        *,
        registry: ServiceRegistry,
        events: EventBus,
        config: Config,
        core_version: str,
        logger: Any = None,
    ) -> None:
        self._registry = registry
        self._events = events
        self._config = config
        self._core_version = core_version
        self._logger = logger or get_logger("modules")
        self._deps = DependencyManager(events=events)
        self._records: dict[str, _ModuleRecord] = {}
        self._history: list[HistoryRecord] = []
        self._started_order: list[str] = []
        self._run: int = 0
        self._max_modules = int(config.get("core.max_modules", 1000))

    # ------------------------------------------------------------------
    # Registration & discovery
    # ------------------------------------------------------------------
    def register(self, module: Module | type[Module]) -> ModuleMetadata:
        """Validate and register a module (instance or class)."""
        if isinstance(module, type):
            if not issubclass(module, Module):
                raise ModuleValidationError(
                    f"{module.__name__} is not a Module subclass",
                    context={"module": module.__name__},
                )
            try:
                module = module()
            except Exception as exc:
                raise ModuleValidationError(
                    f"Failed to instantiate {module.__name__}: {exc}",
                    context={"module": module.__name__},
                ) from exc
        if not isinstance(module, Module):
            raise ModuleValidationError(
                f"Expected Module instance or class, got {type(module).__name__}",
                context={"module": repr(module)},
            )
        meta = get_module_metadata(module)
        meta.validate(self._core_version)

        existing = self._records.get(meta.id)
        if existing is not None and existing.state is not ModuleState.REMOVED:
            raise DuplicateModuleError(
                f"Module {meta.id!r} already registered "
                f"(state={existing.state.value})",
                context={
                    "module": meta.id,
                    "existing_state": existing.state.value,
                    "existing_version": existing.metadata.version,
                },
            )
        if len(self._records) >= self._max_modules:
            raise ModuleError(
                f"Module limit reached ({self._max_modules})",
                code="MODULE_LIMIT",
                context={"module": meta.id, "limit": self._max_modules},
            )

        # Graph first: cycles/duplicates raise before any state mutates.
        self._deps.add_node(
            meta.id, meta.version, meta.dependencies, critical=meta.critical
        )

        rec = _ModuleRecord(instance=module, metadata=meta)
        if existing is not None:
            # Re-registration of a removed module: fresh record, history kept.
            self._records[meta.id] = rec
        else:
            self._records[meta.id] = rec
        self._transition(rec, ModuleState.VALIDATED, reason="metadata validated")
        self._transition(rec, ModuleState.REGISTERED, reason="registered")
        self._logger.debug("registered module %s v%s", meta.id, meta.version)
        return meta

    def discover(
        self, package_name: str, *, register: bool = True
    ) -> tuple[ModuleMetadata, ...]:
        """Import ``package_name`` and find every ``Module`` subclass defined
        inside it (imported re-exports are ignored)."""
        try:
            pkg = importlib.import_module(package_name)
        except Exception as exc:
            raise ModuleValidationError(
                f"Failed to import package {package_name!r}: {exc}",
                code="DISCOVERY_FAILED",
                context={"package": package_name, "cause": type(exc).__name__},
            ) from exc
        pkg_path = getattr(pkg, "__path__", None)
        if pkg_path is None:
            raise ModuleValidationError(
                f"{package_name!r} is not a package",
                code="DISCOVERY_FAILED",
                context={"package": package_name},
            )
        prefix = package_name + "."
        found: list[Module] = []
        seen_ids: dict[str, str] = {}
        for mod_info in sorted(pkgutil.iter_modules(pkg_path, prefix), key=lambda m: m.name):
            try:
                module_obj = importlib.import_module(mod_info.name)
            except Exception as exc:
                raise ModuleValidationError(
                    f"Failed to import {mod_info.name}: {exc}",
                    code="DISCOVERY_FAILED",
                    context={"module": mod_info.name, "cause": type(exc).__name__},
                ) from exc
            for name, obj in sorted(vars(module_obj).items()):
                if not (
                    isinstance(obj, type)
                    and issubclass(obj, Module)
                    and obj is not Module
                    and not inspect.isabstract(obj)
                    and getattr(obj, "__module__", "").startswith(prefix)
                ):
                    continue
                try:
                    instance = obj()
                    meta = get_module_metadata(instance)
                except OmarError:
                    raise
                except Exception as exc:
                    raise ModuleValidationError(
                        f"Failed to instantiate {mod_info.name}.{name}: {exc}",
                        code="DISCOVERY_FAILED",
                        context={"module": f"{mod_info.name}.{name}"},
                    ) from exc
                if meta.id in seen_ids:
                    raise DuplicateModuleError(
                        f"Discovered module id {meta.id!r} defined in both "
                        f"{seen_ids[meta.id]} and {mod_info.name}",
                        context={"module": meta.id, "first": seen_ids[meta.id],
                                 "second": mod_info.name},
                    )
                seen_ids[meta.id] = f"{mod_info.name}.{name}"
                found.append(instance)
        if register:
            for instance in sorted(found, key=lambda m: get_module_metadata(m).id):
                self.register(instance)
        return tuple(get_module_metadata(m) for m in found)

    def unregister(self, module_id: str) -> None:
        """Remove a stopped (or never-started) module from the catalogue."""
        rec = self._get(module_id)
        if rec.state in (
            ModuleState.ACTIVE,
            ModuleState.SUSPENDED,
            ModuleState.INITIALIZING,
            ModuleState.STOPPING,
        ):
            raise InvalidTransitionError(
                f"Cannot unregister module {module_id!r} while "
                f"{rec.state.value}; stop it first",
                context={"module": module_id, "state": rec.state.value},
            )
        self._cleanup(rec, collect=True)
        self._deps.remove_node(module_id)
        self._transition(rec, ModuleState.REMOVED, reason="unregistered")

    # ------------------------------------------------------------------
    # Planning
    # ------------------------------------------------------------------
    def plan(self, *, strict: bool = True) -> ResolutionPlan:
        return self._deps.resolve(
            module_versions={
                mid: rec.metadata.parsed_version
                for mid, rec in self._records.items()
                if rec.state is not ModuleState.REMOVED
            },
            service_available=self._registry.is_available,
            strict=strict,
        )

    @property
    def dependencies(self) -> DependencyManager:
        return self._deps

    # ------------------------------------------------------------------
    # Startup
    # ------------------------------------------------------------------
    def start(self) -> ResolutionPlan:
        """Initialize and activate every registered module in dependency
        order.  Raises before touching any module when the plan itself
        is invalid (cycles, missing deps, version conflicts)."""
        plan = self.plan(strict=True)
        self._run += 1
        run = self._run
        # Note: started_order persists across runs — stop() removes entries
        # as modules stop, so a fresh start begins from a clean slate while
        # a repeated start() keeps already-active modules tracked.

        for mid in plan.order:
            rec = self._records.get(mid)
            if rec is None:
                continue
            if rec.state in (ModuleState.FAILED,) and rec.fail_run == run:
                continue  # failed earlier in this same run
            if rec.state not in (
                ModuleState.REGISTERED,
                ModuleState.STOPPED,
                ModuleState.FAILED,
            ):
                continue  # already ACTIVE/SUSPENDED/etc.
            try:
                self._initialize(rec, run=run)
                self._started_order.append(mid)
            except Exception as exc:
                self._fail(
                    rec,
                    exc,
                    run=run,
                    reason=f"initialization failed: {exc}",
                )
                if rec.metadata.critical:
                    started_before_failure = list(self._started_order)
                    shutdown_errors = self._rollback(
                        f"critical module {mid} failed"
                    )
                    raise ModuleInitializationError(
                        f"Critical module {mid!r} failed to initialize: {exc}",
                        context={
                            "module": mid,
                            "cause": type(exc).__name__,
                            "error": str(exc)[:500],
                            "rolled_back": started_before_failure,
                            "shutdown_errors": shutdown_errors,
                        },
                    ) from exc
                self._logger.warning(
                    "optional module %s failed (%s); continuing", mid, exc
                )
                # Propagate to required dependents (transitive).
                critical_dependents: list[str] = []
                for dep_mid in self._deps.dependents(
                    mid, required_only=True, transitive=True
                ):
                    drec = self._records.get(dep_mid)
                    if drec is None or drec.state in (
                        ModuleState.FAILED,
                        ModuleState.REMOVED,
                        ModuleState.STOPPING,
                        ModuleState.STOPPED,
                    ):
                        # STOPPED dependents (previous run) are retried at
                        # their own turn, where runtime validation reports
                        # the unavailable dependency.
                        continue
                    self._fail(
                        drec,
                        DependencyError(
                            f"Required dependency {mid!r} failed",
                            context={
                                "module": dep_mid,
                                "failed_dependency": mid,
                                "cause": type(exc).__name__,
                            },
                        ),
                        run=run,
                        reason=f"dependency {mid} failed",
                        attempt_shutdown=drec.state
                        in (ModuleState.ACTIVE, ModuleState.SUSPENDED),
                    )
                    if drec.metadata.critical:
                        critical_dependents.append(dep_mid)
                if critical_dependents:
                    # A critical module that cannot start is a core-level
                    # failure: roll back everything and abort safely.
                    started_before_failure = list(self._started_order)
                    culprit = critical_dependents[0]
                    shutdown_errors = self._rollback(
                        f"critical module {culprit} depends on failed {mid}"
                    )
                    raise ModuleInitializationError(
                        f"Critical module {culprit!r} could not start: "
                        f"required dependency {mid!r} failed",
                        context={
                            "module": culprit,
                            "failed_dependency": mid,
                            "critical_dependents": critical_dependents,
                            "cause": type(exc).__name__,
                            "error": str(exc)[:500],
                            "rolled_back": started_before_failure,
                            "shutdown_errors": shutdown_errors,
                        },
                    ) from exc
        return plan

    def start_module(self, module_id: str) -> None:
        """Start a single registered module (for modules registered after
        the engine was already started)."""
        rec = self._get(module_id)
        if rec.state is ModuleState.ACTIVE:
            return
        if rec.state not in (ModuleState.REGISTERED, ModuleState.STOPPED):
            raise InvalidTransitionError(
                f"Module {module_id!r} cannot start from {rec.state.value}",
                context={"module": module_id, "state": rec.state.value},
            )
        self._run += 1
        try:
            self._initialize(rec, run=self._run)
            self._started_order.append(module_id)
        except Exception as exc:
            self._fail(rec, exc, run=self._run, reason=str(exc))
            if rec.metadata.critical:
                raise ModuleInitializationError(
                    f"Critical module {module_id!r} failed: {exc}",
                    context={"module": module_id, "cause": type(exc).__name__},
                ) from exc
            raise ModuleInitializationError(
                f"Module {module_id!r} failed to start: {exc}",
                context={"module": module_id, "cause": type(exc).__name__},
            ) from exc

    def _initialize(self, rec: _ModuleRecord, *, run: int) -> None:
        mid = rec.metadata.id
        self._transition(rec, ModuleState.INITIALIZING, reason="starting")
        rec.started_at = time.time()
        scope_id = f"module:{mid}"
        if not self._registry.has_scope(scope_id):
            self._registry.create_scope(scope_id)
        rec.scope_id = scope_id
        logger = ModuleLoggerAdapter(get_logger(f"module.{mid}"), {"module": mid})
        ctx = LiveModuleContext(
            module_id=mid,
            metadata=rec.metadata,
            registry=self._registry,
            events=self._events,
            config=self._config.module_config(mid),
            logger=logger,
            view=self,
            core_version=self._core_version,
            scope_id=scope_id,
        )
        rec.context = ctx
        # Just-in-time runtime dependency validation.
        self._validate_runtime_deps(rec)
        rec.instance.initialize(ctx)
        rec.instance.activate()
        self._transition(rec, ModuleState.ACTIVE, reason="initialized")

    def _validate_runtime_deps(self, rec: _ModuleRecord) -> None:
        """Validate required dependencies right before initialization."""
        for spec in rec.metadata.dependencies:
            if spec.kind is DependencyKind.MODULE:
                if not spec.required:
                    continue
                target = self._records.get(spec.name)
                if target is None or target.state is ModuleState.REMOVED:
                    raise MissingDependencyError(
                        f"Required module {spec.name!r} is not registered",
                        context={
                            "module": rec.metadata.id,
                            "dependency": spec.name,
                            "kind": "module",
                        },
                    )
                if target.state not in (ModuleState.ACTIVE, ModuleState.SUSPENDED):
                    raise DependencyError(
                        f"Required module {spec.name!r} is "
                        f"{target.state.value}, not usable",
                        code="MODULE_DEPENDENCY_UNAVAILABLE",
                        context={
                            "module": rec.metadata.id,
                            "dependency": spec.name,
                            "dependency_state": target.state.value,
                        },
                    )
                if not spec.constraint.satisfies(target.metadata.parsed_version):
                    raise VersionConflictError(
                        f"Module {spec.name!r} is v{target.metadata.version} "
                        f"but {rec.metadata.id!r} requires {spec.version}",
                        context={
                            "module": rec.metadata.id,
                            "dependency": spec.name,
                            "required": spec.version,
                            "actual": target.metadata.version,
                        },
                    )
            else:  # SERVICE
                if not spec.required:
                    continue
                if not self._registry.is_available(spec.name):
                    raise MissingDependencyError(
                        f"Required service {spec.name!r} is not available",
                        code="MISSING_SERVICE_DEPENDENCY",
                        context={
                            "module": rec.metadata.id,
                            "dependency": spec.name,
                            "kind": "service",
                            "explanation": (
                                f"Service {spec.name!r} must be registered "
                                "before this module initializes; declare a "
                                "module dependency on its provider module"
                            ),
                        },
                    )

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    def stop(self, reason: str = "shutdown") -> None:
        """Stop every running module in reverse start order.

        A failure in one module's shutdown never prevents the others
        from stopping; all failures are aggregated and raised at the
        end as :class:`ModuleShutdownError`.
        """
        errors: list[dict[str, str]] = []
        for mid in self._stop_order():
            rec = self._records.get(mid)
            if rec is None or rec.state not in _NEEDS_STOP:
                continue
            self._transition(rec, ModuleState.STOPPING, reason=reason)
            shutdown_error: str | None = None
            try:
                rec.instance.shutdown(reason)
            except Exception as exc:  # noqa: BLE001 - aggregated below
                shutdown_error = f"{type(exc).__name__}: {exc}"
            cleanup_errors = self._cleanup(rec)
            if shutdown_error or cleanup_errors:
                parts = ([shutdown_error] if shutdown_error else []) + cleanup_errors
                text = "; ".join(parts)
                errors.append({"module": mid, "error": text})
                rec.error = text[:1000]
                self._transition(rec, ModuleState.FAILED, reason="shutdown failed",
                                error=text)
            else:
                rec.error = ""
                self._transition(rec, ModuleState.STOPPED, reason=reason)
            if mid in self._started_order:
                self._started_order.remove(mid)
        if errors:
            raise ModuleShutdownError(
                f"{len(errors)} module(s) failed to shut down cleanly",
                context={"failures": errors, "reason": reason},
            )

    def _stop_order(self) -> list[str]:
        needs = [
            mid
            for mid, rec in self._records.items()
            if rec.state in _NEEDS_STOP
        ]
        ordered = [m for m in reversed(self._started_order) if m in needs]
        ordered += sorted(
            (m for m in needs if m not in ordered), reverse=True
        )
        return ordered

    def _rollback(self, reason: str) -> list[dict[str, str]]:
        """Best-effort stop of everything started so far (startup failure)."""
        errors: list[dict[str, str]] = []
        for mid in list(reversed(self._started_order)):
            rec = self._records.get(mid)
            if rec is None or rec.state not in _NEEDS_STOP:
                continue
            try:
                self._transition(rec, ModuleState.STOPPING, reason=reason)
                rec.instance.shutdown(reason)
                cleanup = self._cleanup(rec)
                if cleanup:
                    rec.error = "; ".join(cleanup)[:1000]
                    self._transition(rec, ModuleState.FAILED,
                                    reason="cleanup failed", error=rec.error)
                    errors.append({"module": mid, "error": rec.error})
                else:
                    rec.error = ""
                    self._transition(rec, ModuleState.STOPPED, reason=reason)
            except Exception as exc:  # noqa: BLE001
                text = f"{type(exc).__name__}: {exc}"
                errors.append({"module": mid, "error": text})
                try:
                    self._cleanup(rec, collect=True)
                    if rec.state is not ModuleState.FAILED:
                        self._transition(rec, ModuleState.FAILED,
                                        reason="rollback failed", error=text)
                except InvalidTransitionError:  # pragma: no cover - defensive
                    pass
        self._started_order.clear()
        return errors

    # ------------------------------------------------------------------
    # Suspend / resume
    # ------------------------------------------------------------------
    def suspend(self, module_id: str, reason: str = "suspended") -> None:
        rec = self._get(module_id)
        if rec.state is ModuleState.SUSPENDED:
            return
        if rec.state is not ModuleState.ACTIVE:
            raise InvalidTransitionError(
                f"Module {module_id!r} must be ACTIVE to suspend "
                f"(currently {rec.state.value})",
                context={"module": module_id, "state": rec.state.value},
            )
        rec.instance.suspend(reason)  # hook first: state changes only on success
        self._transition(rec, ModuleState.SUSPENDED, reason=reason)

    def resume(self, module_id: str) -> None:
        rec = self._get(module_id)
        if rec.state is ModuleState.ACTIVE:
            return
        if rec.state is not ModuleState.SUSPENDED:
            raise InvalidTransitionError(
                f"Module {module_id!r} must be SUSPENDED to resume "
                f"(currently {rec.state.value})",
                context={"module": module_id, "state": rec.state.value},
            )
        rec.instance.resume()
        self._transition(rec, ModuleState.ACTIVE, reason="resumed")

    # ------------------------------------------------------------------
    # Failure handling / recovery
    # ------------------------------------------------------------------
    def _fail(
        self,
        rec: _ModuleRecord,
        exc: BaseException,
        *,
        run: int,
        reason: str,
        attempt_shutdown: bool = False,
    ) -> None:
        mid = rec.metadata.id
        if attempt_shutdown and rec.state in (
            ModuleState.ACTIVE,
            ModuleState.SUSPENDED,
            ModuleState.INITIALIZING,
        ):
            try:
                rec.instance.shutdown(reason)
            except Exception as shutdown_exc:  # noqa: BLE001
                exc = DependencyError(
                    f"{exc} (additionally, shutdown failed: {shutdown_exc})",
                    context={"module": mid, "original": type(exc).__name__},
                )
        cleanup_errors = self._cleanup(rec)
        text = f"{type(exc).__name__}: {exc}"
        if cleanup_errors:
            text += " | cleanup: " + "; ".join(cleanup_errors)
        rec.error = text[:1000]
        rec.last_exception = exc
        rec.fail_run = run
        if rec.state is not ModuleState.FAILED:
            if rec.state is ModuleState.REMOVED:  # pragma: no cover - defensive
                return
            self._transition(
                rec, ModuleState.FAILED, reason=reason, error=rec.error
            )
        else:  # pragma: no cover - already FAILED
            self._events.emit(
                "module.failed",
                {"module": mid, "error": rec.error, "reason": reason},
                source=mid,
            )
        if mid in self._started_order:
            self._started_order.remove(mid)

    def _cleanup(self, rec: _ModuleRecord, *, collect: bool = False) -> list[str]:
        """Dispose the module's service scope and remove owned services.

        Returns cleanup error messages (never raises unless used via
        ``remove_owner(raise_on_error=True)`` paths in tests).
        """
        errors: list[str] = []
        mid = rec.metadata.id
        if rec.scope_id:
            _removed, scope_errors = self._registry.dispose_scope(rec.scope_id)
            errors.extend(scope_errors)
            rec.scope_id = None
        _removed, owner_errors = self._registry.remove_owner(mid)
        errors.extend(owner_errors)
        rec.context = None
        return errors

    # ------------------------------------------------------------------
    # Queries & views (ModuleView protocol)
    # ------------------------------------------------------------------
    def _get(self, module_id: str) -> _ModuleRecord:
        rec = self._records.get(module_id)
        if rec is None:
            raise ModuleNotFoundError(
                f"Module {module_id!r} is not registered",
                context={
                    "module": module_id,
                    "registered": sorted(self._records)[:20],
                },
            )
        return rec

    def state_of(self, module_id: str) -> ModuleState | None:
        rec = self._records.get(module_id)
        return rec.state if rec else None

    def info_of(self, module_id: str) -> ModuleInfo | None:
        rec = self._records.get(module_id)
        if rec is None:
            return None
        return ModuleInfo.from_metadata(rec.metadata, rec.state, rec.error)

    def state(self, module_id: str) -> ModuleState:
        return self._get(module_id).state

    def info(self, module_id: str) -> ModuleInfo:
        return self.info_of(module_id)  # type: ignore[return-value]

    def infos(self, *, include_removed: bool = False) -> tuple[ModuleInfo, ...]:
        out = []
        for mid in sorted(self._records):
            rec = self._records[mid]
            if rec.state is ModuleState.REMOVED and not include_removed:
                continue
            out.append(ModuleInfo.from_metadata(rec.metadata, rec.state, rec.error))
        return tuple(out)

    def instance(self, module_id: str) -> Module:
        """Direct module instance access — *core/testing use only*;
        modules themselves only ever see their context."""
        return self._get(module_id).instance

    def history(
        self, module_id: str | None = None, *, limit: int = 500
    ) -> tuple[HistoryRecord, ...]:
        records = [
            h for h in self._history if module_id is None or h.entity == module_id
        ]
        return tuple(records[-limit:])

    def started_order(self) -> tuple[str, ...]:
        return tuple(self._started_order)

    # ------------------------------------------------------------------
    # Health & stats
    # ------------------------------------------------------------------
    def module_health(self) -> dict[str, ModuleHealth]:
        out: dict[str, ModuleHealth] = {}
        for mid, rec in sorted(self._records.items()):
            if rec.state in (ModuleState.REMOVED,):
                continue
            if rec.state is ModuleState.FAILED:
                out[mid] = ModuleHealth(
                    status=HealthStatus.FAILED,
                    message=rec.error[:300],
                )
                continue
            if rec.state is ModuleState.SUSPENDED:
                out[mid] = ModuleHealth(
                    status=HealthStatus.DEGRADED, message="suspended"
                )
                continue
            if rec.state in (ModuleState.REGISTERED, ModuleState.STOPPED):
                out[mid] = ModuleHealth(
                    status=HealthStatus.STOPPED,
                    message=rec.state.value.lower(),
                )
                continue
            try:
                out[mid] = rec.instance.health()
            except Exception as exc:  # noqa: BLE001
                out[mid] = ModuleHealth(
                    status=HealthStatus.DEGRADED,
                    message=f"health() raised {type(exc).__name__}: {exc}"[:300],
                )
        return out

    def stats(self) -> dict[str, Any]:
        by_state: dict[str, int] = {}
        for rec in self._records.values():
            by_state[rec.state.value] = by_state.get(rec.state.value, 0) + 1
        return {
            "total": len(self._records),
            "by_state": dict(sorted(by_state.items())),
            "started_order": list(self._started_order),
            "run": self._run,
            "history_records": len(self._history),
            "failures": sum(
                1 for r in self._records.values() if r.state is ModuleState.FAILED
            ),
        }

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------
    def _transition(
        self,
        rec: _ModuleRecord,
        target: ModuleState,
        *,
        reason: str = "",
        error: str = "",
    ) -> None:
        previous = rec.state
        assert_module_transition(previous, target)
        rec.state = target
        rec.transitions += 1
        if target is ModuleState.INITIALIZING:
            rec.error = ""
        elif target is ModuleState.FAILED:
            rec.error = error or rec.error
        elif target in (ModuleState.STOPPED, ModuleState.ACTIVE):
            rec.error = ""
        self._history.append(
            HistoryRecord(
                entity=rec.metadata.id,
                from_state=previous.value,
                to_state=target.value,
                timestamp=time.time(),
                reason=reason,
                error=(error or "")[:300],
            )
        )
        payload: dict[str, Any] = {
            "module": rec.metadata.id,
            "state": target.value,
            "previous": previous.value,
            "reason": reason,
        }
        if target is ModuleState.FAILED:
            payload["error"] = (error or "")[:300]
        self._events.emit(
            f"module.{target.value.lower()}", payload, source=rec.metadata.id
        )
