"""``market.data`` — market data intelligence (Group B).

Services: bars (normalized OHLCV + raw provenance + conflicts),
quality (measurable dimensions), availability (explicit statuses),
corporate actions (splits/dividends + documented adjustment).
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

from .actions import CorporateActionService
from .availability import AvailabilityService
from .bars import BarService
from .quality import QualityService
from .store import MarketStore

SERVICE_BARS = "market.bars"
SERVICE_QUALITY = "market.quality"
SERVICE_AVAILABILITY = "market.availability"
SERVICE_ACTIONS = "market.actions"


class MarketModule(Module):
    metadata = ModuleMetadata(
        id="market.data",
        name="Market Data Engine",
        version="1.0.0",
        api_version="1.0",
        description=(
            "Normalized OHLCV bars with raw provider preservation, "
            "conflict accounting, quality scoring, explicit data "
            "availability, and corporate actions."),
        critical=False,
        dependencies=(
            DependencySpec(name="data.infrastructure",
                           kind=DependencyKind.MODULE, required=True,
                           reason="bar persistence"),
            DependencySpec(name="finance.core",
                           kind=DependencyKind.MODULE, required=False,
                           reason="calendars + instrument identity"),
        ),
        capabilities=(
            "market.bars:ingest", "market.bars:query",
            "market.quality:assess", "market.availability:status",
            "market.actions:record",
        ),
        tags=("market", "ohlcv", "phase2"),
    )

    def __init__(self) -> None:
        self._context: Any = None
        self._store: MarketStore | None = None
        self._bars: BarService | None = None
        self._quality: QualityService | None = None
        self._availability: AvailabilityService | None = None
        self._actions: CorporateActionService | None = None
        self._initialized = False
        self._init_error = ""

    # -- calendar resolution (finance optional) ---------------------------
    def _calendar_for(self, instrument_id: str) -> Any:
        """Resolve a market calendar for an instrument: its exchange
        code if registered, else asset-class fallback (finance.core)."""
        if self._context is None:
            return None
        cals = self._context.try_resolve("finance.calendars")
        if cals is None:
            return None
        instruments = self._context.try_resolve("finance.instruments")
        code = ""
        if instruments is not None:
            inst = instruments.get(instrument_id)
            if inst is not None:
                code = inst.exchange or inst.asset_class.value
        if not code:
            code = instrument_id.split(":")[0] if ":" in instrument_id else ""
        try:
            return cals.get(code) if code else None
        except Exception:                     # noqa: BLE001 — fallback
            try:
                return cals.get(instrument_id.split(":")[0])
            except Exception:                 # noqa: BLE001
                return None

    def _emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        if self._context is None:
            return
        try:
            self._context.emit(topic, payload)
        except Exception:                     # noqa: BLE001
            pass

    # -- lifecycle --------------------------------------------------------
    def initialize(self, context: Any) -> None:
        self._context = context
        self._init_error = ""
        try:
            repos = context.resolve("data.repository")
            self._store = MarketStore(repos, namespace="market")
            self._store.ensure_schemas()
            self._actions = CorporateActionService(self._store)
            self._bars = BarService(
                self._store, calendar_fn=self._calendar_for,
                emit=self._emit)
            self._quality = QualityService(
                self._store, calendar_fn=self._calendar_for)
            self._availability = AvailabilityService(
                self._store, calendar_fn=self._calendar_for)
            for name, instance, iface, purpose in (
                (SERVICE_BARS, self._bars, BarService,
                 "normalized OHLCV + raw provenance"),
                (SERVICE_QUALITY, self._quality, QualityService,
                 "measurable quality dimensions"),
                (SERVICE_AVAILABILITY, self._availability,
                 AvailabilityService, "explicit availability status"),
                (SERVICE_ACTIONS, self._actions,
                 CorporateActionService, "splits/dividends"),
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
        self._emit("market.module.activated",
                   {"module": self.metadata.id})

    def suspend(self, reason: str) -> None:
        self._emit("market.module.suspended", {"reason": reason})

    def resume(self) -> None:
        self._emit("market.module.resumed", {})

    def shutdown(self, reason: str) -> None:
        self._emit("market.module.stopped", {"reason": reason})
        self._initialized = False

    def health(self) -> ModuleHealth:
        if not self._initialized or self._store is None:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error or "not initialized",
                details={"initialized": False})
        try:
            bars = self._store.count_bars()
            series = 0
            conflicts = len(self._store.list_conflicts(
                filters=[__import__("omar_data.types", fromlist=["FilterSpec"])
                         .FilterSpec("resolution", value="open")]))
            return ModuleHealth(
                status=HealthStatus.OK if conflicts == 0
                else HealthStatus.DEGRADED,
                message="ok" if conflicts == 0
                else f"{conflicts} open data conflicts",
                details={"initialized": True, "bars": bars,
                         "open_conflicts": conflicts})
        except Exception as exc:              # noqa: BLE001
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=f"health check failed: {exc}"[:300],
                details={"initialized": True})


__all__ = ["MarketModule"]
