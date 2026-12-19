"""``analysis.engine`` — fundamental, technical, valuation and
macro analysis (Group C).

Depends on ``market.data`` (price history) and ``finance.core``
(calendars/instruments); publishes ``analysis.*`` reports.
"""

from __future__ import annotations

from typing import Any

from omar_core.health import HealthStatus
from omar_core.module import (
    DependencyKind,
    DependencySpec,
    Module,
    ModuleHealth,
    ModuleMetadata,
)
from omar_core.registry import ServiceLifetime

from .fundamentals import FundamentalService
from .macro import MacroService
from .store import AnalysisStore
from .technical import TechnicalService
from .valuation import ValuationService

SERVICE_FUNDAMENTALS = "analysis.fundamentals"
SERVICE_TECHNICAL = "analysis.technical"
SERVICE_VALUATION = "analysis.valuation"
SERVICE_MACRO = "analysis.macro"


class AnalysisModule(Module):
    metadata = ModuleMetadata(
        id="analysis.engine",
        name="Analysis Engine",
        version="1.0.0",
        api_version="1.0",
        description=(
            "Fundamental analysis with explicit formulas, technical "
            "indicators without look-ahead, valuation models with "
            "visible assumptions, macro relationships classified "
            "observed/theoretical/statistical/hypothesis."),
        critical=False,
        dependencies=(
            DependencySpec(name="market.data",
                           kind=DependencyKind.MODULE, required=True,
                           reason="price history for technicals"),
            DependencySpec(name="finance.core",
                           kind=DependencyKind.MODULE, required=False,
                           reason="instrument context"),
        ),
        capabilities=(
            "analysis.fundamentals:compute",
            "analysis.technical:indicators",
            "analysis.valuation:dcf",
            "analysis.macro:classify",
        ),
        tags=("analysis", "valuation", "phase2"),
    )

    def __init__(self) -> None:
        self._context: Any = None
        self._store: AnalysisStore | None = None
        self._fund: FundamentalService | None = None
        self._tech: TechnicalService | None = None
        self._val: ValuationService | None = None
        self._macro: MacroService | None = None
        self._initialized = False
        self._init_error = ""
        self._reports = 0

    # ---------------------------------------------------------- lifecycle
    def initialize(self, context: Any) -> None:
        self._context = context
        self._init_error = ""
        try:
            repos = context.resolve("data.repository")
            self._store = AnalysisStore(repos, namespace="analysis")
            self._store.ensure_schemas()
            self._fund = FundamentalService()
            self._tech = TechnicalService()
            self._val = ValuationService()
            self._macro = MacroService()
            context.register(
                "analysis.store", lambda: self._store,
                lifetime=ServiceLifetime.SINGLETON,
                interface=AnalysisStore,
                metadata={"purpose": "analysis report persistence"})
            for name, instance, iface, purpose in (
                (SERVICE_FUNDAMENTALS, self._fund,
                 FundamentalService, "explicit-formula metrics"),
                (SERVICE_TECHNICAL, self._tech, TechnicalService,
                 "warm-up-safe indicators"),
                (SERVICE_VALUATION, self._val, ValuationService,
                 "DCF/relative/dividend/scenarios"),
                (SERVICE_MACRO, self._macro, MacroService,
                 "classified macro relationships"),
            ):
                context.register(
                    name, lambda inst=instance: inst,
                    lifetime=ServiceLifetime.SINGLETON,
                    interface=iface, metadata={"purpose": purpose})
            self._initialized = True
        except Exception as exc:              # noqa: BLE001
            self._initialized = False
            self._init_error = f"{type(exc).__name__}: {exc}"
            raise

    def activate(self) -> None:
        try:
            self._context.emit("analysis.module.activated",
                               {"module": self.metadata.id})
        except Exception:                     # noqa: BLE001
            pass

    def suspend(self, reason: str) -> None:
        try:
            self._context.emit("analysis.module.suspended",
                               {"reason": reason})
        except Exception:                     # noqa: BLE001
            pass

    def resume(self) -> None:
        pass

    def shutdown(self, reason: str) -> None:
        self._initialized = False

    def health(self) -> ModuleHealth:
        if not self._initialized:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error or "not initialized",
                details={"initialized": False})
        try:
            rows = self._store.list_valuations(limit=1) \
                if self._store else []
            return ModuleHealth(
                status=HealthStatus.OK, message="ok",
                details={"initialized": True,
                         "services": 4})
        except Exception as exc:              # noqa: BLE001
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=f"health check failed: {exc}"[:300],
                details={"initialized": True})


__all__ = ["AnalysisModule"]
