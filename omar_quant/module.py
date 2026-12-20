"""``quant.foundation`` — quantitative data & strategy foundation
(Phase 3 Groups A+B).

Services:

* ``quant.snapshot`` — deterministic dataset snapshots (provenance,
  content hash, gap/conflict/quality detail, verify-on-load)
* ``quant.features`` — versioned causal feature engine delegating
  indicators to ``analysis.technical``
* ``quant.strategies`` — declarative strategy specs, validation,
  lifecycle registry, research templates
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

from .features import FeatureService
from .snapshot import DatasetSnapshotService
from .store import QuantStore
from .strategy import StrategyRegistry

SERVICE_SNAPSHOT = "quant.snapshot"
SERVICE_FEATURES = "quant.features"
SERVICE_STRATEGIES = "quant.strategies"


class QuantModule(Module):
    metadata = ModuleMetadata(
        id="quant.foundation",
        name="Quantitative Foundation",
        version="1.0.0",
        api_version="1.0",
        description=(
            "Dataset snapshots, causal feature pipeline, and the "
            "declarative (non-executable) strategy engine: "
            "validation, lifecycle, templates."),
        critical=False,
        dependencies=(
            DependencySpec(name="data.infrastructure",
                           kind=DependencyKind.MODULE,
                           required=True,
                           reason="snapshot/strategy persistence"),
            DependencySpec(name="market.data",
                           kind=DependencyKind.MODULE,
                           required=True,
                           reason="historical bars"),
            DependencySpec(name="analysis.engine",
                           kind=DependencyKind.MODULE,
                           required=True,
                           reason="indicator computation"),
            DependencySpec(name="finance.core",
                           kind=DependencyKind.MODULE,
                           required=False,
                           reason="instrument identity"),
        ),
        capabilities=(
            "quant.snapshot:create", "quant.snapshot:verify",
            "quant.features:compute",
            "quant.strategies:validate",
            "quant.strategies:register",
        ),
        tags=("quant", "strategy", "phase3"),
    )

    def __init__(self) -> None:
        self._context: Any = None
        self._store: QuantStore | None = None
        self._snapshot: DatasetSnapshotService | None = None
        self._features: FeatureService | None = None
        self._strategies: StrategyRegistry | None = None
        self._initialized = False
        self._init_error = ""

    # --------------------------------------------------------- lifecycle
    def initialize(self, context: Any) -> None:
        self._context = context
        self._init_error = ""
        self._initialized = False
        try:
            bars = context.resolve("market.bars")
            technical = context.resolve("analysis.technical")
            factory = context.resolve("data.repository")
            self._store = QuantStore(factory, namespace="quant")
            self._store.ensure_schemas()
            quality = context.try_resolve("market.quality")
            availability = context.try_resolve("market.availability")
            actions = context.try_resolve("market.actions")
            self._features = FeatureService(bars, technical)
            self._snapshot = DatasetSnapshotService(
                bars, self._store, quality=quality,
                availability=availability, actions=actions)
            self._strategies = StrategyRegistry(
                self._store, features=self._features)
            for name, instance, iface, purpose in (
                (SERVICE_SNAPSHOT, self._snapshot,
                 DatasetSnapshotService, "dataset snapshots"),
                (SERVICE_FEATURES, self._features,
                 FeatureService, "causal features"),
                (SERVICE_STRATEGIES, self._strategies,
                 StrategyRegistry, "strategy registry"),
            ):
                context.register(
                    name, lambda inst=instance: inst,
                    lifetime=ServiceLifetime.SINGLETON,
                    interface=iface, metadata={"purpose": purpose})
            self._initialized = True
        except Exception as exc:  # degrade this module only
            self._init_error = f"{type(exc).__name__}: {exc}"

    def activate(self) -> None:
        if not self._initialized:
            raise RuntimeError(
                f"quant.foundation unavailable: {self._init_error}")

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
            message=(f"snapshots/features/strategies ready "
                     f"(engine {FeatureService.ENGINE_VERSION})"),
            details={"engine_version": FeatureService.ENGINE_VERSION,
                     "initialized": True})
