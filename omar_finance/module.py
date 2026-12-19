"""``finance.core`` — canonical financial instrument intelligence.

Lifecycle module: builds the persistent store, registers services,
optional linkage to memory/evidence/acquisition at execution time.
"""

from __future__ import annotations

from typing import Any, Mapping

from omar_core.health import HealthStatus
from omar_core.module import (
    DependencyKind,
    DependencySpec,
    Module,
    ModuleHealth,
    ModuleMetadata,
)
from omar_core.registry import ServiceLifetime

from .calendars import CalendarRegistry
from .capabilities import CapabilityService
from .instruments import InstrumentService
from .store import FinanceStore

SERVICE_INSTRUMENTS = "finance.instruments"
SERVICE_CALENDARS = "finance.calendars"
SERVICE_CAPABILITIES = "finance.capabilities"


class FinanceModule(Module):
    """Canonical instruments, calendars, provider capabilities."""

    metadata = ModuleMetadata(
        id="finance.core",
        name="Finance Domain Foundation",
        version="1.0.0",
        api_version="1.0",
        description=(
            "Canonical instrument identity for all asset classes, "
            "symbol/exchange normalization, market calendars, and "
            "provider capability declarations."),
        critical=False,
        dependencies=(
            DependencySpec(
                name="data.infrastructure",
                kind=DependencyKind.MODULE,
                required=True,
                reason="persistent instrument registry"),
        ),
        capabilities=(
            "finance.instruments:register",
            "finance.instruments:resolve",
            "finance.instruments:search",
            "finance.calendars:trading_days",
            "finance.capabilities:discover",
        ),
        tags=("finance", "instruments", "phase2"),
    )

    def __init__(self) -> None:
        self._context: Any = None
        self._store: FinanceStore | None = None
        self._instruments: InstrumentService | None = None
        self._calendars: CalendarRegistry | None = None
        self._capabilities: CapabilityService | None = None
        self._initialized = False
        self._init_error = ""

    # -- lifecycle --------------------------------------------------------
    def initialize(self, context: Any) -> None:
        self._context = context
        self._init_error = ""
        try:
            repos = context.resolve("data.repository")
            self._store = FinanceStore(repos, namespace="finance")
            self._store.ensure_schemas()
            self._calendars = CalendarRegistry()
            self._instruments = InstrumentService(
                self._store, context=context,
                emit=self._safe_emit)
            self._capabilities = CapabilityService(context=context)
            for name, instance, interface, purpose in (
                (SERVICE_INSTRUMENTS, self._instruments, InstrumentService,
                 "canonical instrument registry + resolution"),
                (SERVICE_CALENDARS, self._calendars, CalendarRegistry,
                 "market calendars / trading-day arithmetic"),
                (SERVICE_CAPABILITIES, self._capabilities,
                 CapabilityService,
                 "declared provider capabilities (honest status)"),
            ):
                context.register(
                    name,
                    lambda inst=instance: inst,
                    lifetime=ServiceLifetime.SINGLETON,
                    interface=interface,
                    metadata={"purpose": purpose},
                )
            self._initialized = True
        except Exception as exc:              # noqa: BLE001 — surfaced
            self._initialized = False
            self._init_error = f"{type(exc).__name__}: {exc}"
            raise

    def _safe_emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        if self._context is None:
            return
        try:
            self._context.emit(topic, payload)
        except Exception:                     # noqa: BLE001
            pass

    def activate(self) -> None:
        self._safe_emit("finance.module.activated", {
            "module": self.metadata.id,
            "version": self.metadata.version})

    def suspend(self, reason: str) -> None:
        self._safe_emit("finance.module.suspended", {"reason": reason})

    def resume(self) -> None:
        self._safe_emit("finance.module.resumed", {})

    def shutdown(self, reason: str) -> None:
        self._safe_emit("finance.module.stopped", {"reason": reason})
        self._initialized = False

    # -- health -----------------------------------------------------------
    def health(self) -> ModuleHealth:
        if not self._initialized or self._store is None:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error or "not initialized",
                details={"initialized": False})
        try:
            counts = {
                "instruments": self._store.count_instruments(),
            }
            # linkage availability is informational, not a failure
            linkage = {
                "memory": self._context.try_resolve(
                    "memory.entity_registry") is not None
                if self._context else False,
                "claims": self._context.try_resolve(
                    "claims.registry") is not None
                if self._context else False,
                "acquisition": self._context.try_resolve(
                    "acquisition.instruments") is not None
                if self._context else False,
            }
            return ModuleHealth(
                status=HealthStatus.OK,
                message="ok",
                details={"initialized": True, "counts": counts,
                         "linkage": linkage})
        except Exception as exc:              # noqa: BLE001 — honest
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=f"health check failed: {exc}"[:300],
                details={"initialized": True})


__all__ = ["FinanceModule"]
