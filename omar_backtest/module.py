"""``backtest.engine`` — historical simulation engine (Phase 3
Groups C–F).

Services:

* ``backtest.engine`` — chronological bar-event simulation with
  audit trail, next-bar-open execution, portfolio accounting,
  risk metrics and sizing
* ``backtest.execution`` — the simulated execution engine alone
  (order lifecycle, fills, costs) for paper trading reuse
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

from .engine import BacktestEngine
from .execution import ExecutionConfig, ExecutionEngine
from .store import BacktestStore

SERVICE_ENGINE = "backtest.engine"
SERVICE_EXECUTION = "backtest.execution"


class BacktestModule(Module):
    metadata = ModuleMetadata(
        id="backtest.engine",
        name="Backtest & Simulation Engine",
        version="1.0.0",
        api_version="1.0",
        description=(
            "Strict chronological historical simulation: causal "
            "signals, simulated execution with costs, portfolio "
            "accounting, risk metrics, audit trail. Simulation "
            "only — never contacts a broker."),
        critical=False,
        dependencies=(
            DependencySpec(name="data.infrastructure",
                           kind=DependencyKind.MODULE,
                           required=True,
                           reason="run persistence"),
            DependencySpec(name="market.data",
                           kind=DependencyKind.MODULE,
                           required=True,
                           reason="historical bars"),
            DependencySpec(name="quant.foundation",
                           kind=DependencyKind.MODULE,
                           required=True,
                           reason="snapshots + features + "
                                  "strategy specs"),
            DependencySpec(name="analysis.engine",
                           kind=DependencyKind.MODULE,
                           required=True,
                           reason="indicators"),
        ),
        capabilities=(
            "backtest.engine:run",
            "backtest.execution:orders",
            "backtest.engine:replay",
        ),
        tags=("backtest", "simulation", "phase3"),
    )

    def __init__(self) -> None:
        self._context: Any = None
        self._store: BacktestStore | None = None
        self._engine: BacktestEngine | None = None
        self._execution: ExecutionEngine | None = None
        self._initialized = False
        self._init_error = ""

    def initialize(self, context: Any) -> None:
        self._context = context
        self._init_error = ""
        self._initialized = False
        try:
            bars = context.resolve("market.bars")
            features = context.resolve("quant.features")
            snapshots = context.resolve("quant.snapshot")
            factory = context.resolve("data.repository")
            self._store = BacktestStore(factory,
                                        namespace="backtest")
            self._store.ensure_schemas()
            actions = context.try_resolve("market.actions")
            # no session filter by default: the snapshot already
            # contains only observed (tradable) bars; calendar-based
            # session gating is available by injecting calendar_fn
            self._engine = BacktestEngine(
                bars, features, snapshots, self._store,
                actions=actions, calendar_fn=None)
            self._execution = ExecutionEngine(ExecutionConfig())
            for name, instance, iface, purpose in (
                (SERVICE_ENGINE, self._engine, BacktestEngine,
                 "historical simulation"),
                (SERVICE_EXECUTION, self._execution,
                 ExecutionEngine, "simulated execution"),
            ):
                context.register(
                    name, lambda inst=instance: inst,
                    lifetime=ServiceLifetime.SINGLETON,
                    interface=iface, metadata={"purpose": purpose})
            self._initialized = True
        except Exception as exc:
            self._init_error = f"{type(exc).__name__}: {exc}"

    def activate(self) -> None:
        if not self._initialized:
            raise RuntimeError(
                f"backtest.engine unavailable: {self._init_error}")

    def shutdown(self, reason: str = "") -> None:
        self._initialized = False

    def health(self) -> ModuleHealth:
        if not self._initialized:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error or "not initialized",
                details={"initialized": False})
        return ModuleHealth(
            status=HealthStatus.OK,
            message="simulation engine ready (simulation-only)",
            details={"initialized": True,
                     "mode": "simulation"})
