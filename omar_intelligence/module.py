"""``intelligence.research`` — 8 specialist AI agents + synthesis +
mission control (Group F).

Built strictly on ``omar_ai``: agents call ``ai.inference`` only;
budget state comes from ``ai.budget``. No second provider framework.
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

from .agents import AgentRegistry
from .features import FeatureService
from .mission_control import MissionControlService
from .service import IntelligenceService
from .store import IntelligenceStore

SERVICE_AGENTS = "intelligence.agents"
SERVICE_MAIN = "intelligence.service"
SERVICE_CONTROL = "intelligence.mission_control"
SERVICE_FEATURES = "intelligence.features"


class IntelligenceModule(Module):
    metadata = ModuleMetadata(
        id="intelligence.research",
        name="Intelligence Research",
        version="1.0.0",
        api_version="1.0",
        description=(
            "Eight specialist AI agents on omar_ai (single provider "
            "framework, non-bypassable budget), deterministic "
            "synthesis that preserves disagreements, and mission "
            "control status."),
        critical=False,
        dependencies=(
            DependencySpec(name="data.infrastructure",
                           kind=DependencyKind.MODULE, required=True,
                           reason="run/mission persistence"),
            DependencySpec(name="ai.intelligence",
                           kind=DependencyKind.MODULE, required=False,
                           reason="inference + budget (agents BLOCK "
                                  "honestly when absent)"),
            DependencySpec(name="research.engine",
                           kind=DependencyKind.MODULE, required=False,
                           reason="screening/report inputs"),
            DependencySpec(name="market.data",
                           kind=DependencyKind.MODULE, required=False,
                           reason="market inputs"),
            DependencySpec(name="news.intelligence",
                           kind=DependencyKind.MODULE, required=False,
                           reason="news inputs"),
            DependencySpec(name="memory.knowledge",
                           kind=DependencyKind.MODULE, required=False,
                           reason="mission outcome facts"),
            DependencySpec(name="analysis.engine",
                           kind=DependencyKind.MODULE, required=False,
                           reason="what-if/stress valuation inputs"),
        ),
        capabilities=(
            "intelligence.agents:run",
            "intelligence.service:synthesize",
            "intelligence.service:mission",
            "intelligence.mission_control:status",
        ),
        tags=("intelligence", "agents", "phase2"),
    )

    def __init__(self) -> None:
        self._context: Any = None
        self._store: IntelligenceStore | None = None
        self._registry: AgentRegistry | None = None
        self._service: IntelligenceService | None = None
        self._control: MissionControlService | None = None
        self._features: FeatureService | None = None
        self._initialized = False
        self._init_error = ""

    def _emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        if self._context is None:
            return
        try:
            self._context.emit(topic, payload)
        except Exception:                     # noqa: BLE001
            pass

    def initialize(self, context: Any) -> None:
        self._context = context
        self._init_error = ""
        try:
            repos = context.resolve("data.repository")
            self._store = IntelligenceStore(repos,
                                            namespace="intelligence")
            self._store.ensure_schemas()
            self._registry = AgentRegistry()
            inference = context.try_resolve("ai.inference")
            budget = context.try_resolve("ai.budget")
            self._service = IntelligenceService(
                self._store, registry=self._registry,
                inference=inference, budget=budget,
                emit=self._emit)
            self._control = MissionControlService(
                self._store, service=self._service,
                inference=inference, budget=budget)
            self._features = FeatureService(context=context)
            facts = context.try_resolve("memory.fact_repository")
            if facts is not None and self._service is not None:
                self._service.bind(facts=facts)
            for name, instance, iface, purpose in (
                (SERVICE_AGENTS, self._registry, AgentRegistry,
                 "specialist fleet definitions"),
                (SERVICE_MAIN, self._service, IntelligenceService,
                 "agent runs + synthesis + missions"),
                (SERVICE_CONTROL, self._control,
                 MissionControlService, "fleet/budget/mission status"),
                (SERVICE_FEATURES, self._features, FeatureService,
                 "radar/ripple/xray/trap/whatif/timemachine/"
                 "mirror/stress"),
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
        self._emit("intelligence.module.activated",
                   {"module": self.metadata.id,
                    "agents": (self._registry.ids()
                               if self._registry else [])})

    def suspend(self, reason: str) -> None:
        self._emit("intelligence.module.suspended", {"reason": reason})

    def resume(self) -> None:
        pass

    def shutdown(self, reason: str) -> None:
        self._initialized = False

    def health(self) -> ModuleHealth:
        if not self._initialized or self._service is None:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error or "not initialized",
                details={"initialized": False})
        try:
            n_agents = len(self._service.registry)
            control = self._control.status(recent=1) \
                if self._control else {}
            inf_ok = bool(control.get("inference", {}).get(
                "available"))
            budget_stopped = bool(control.get("budget", {}).get(
                "stopped"))
            if not inf_ok:
                msg = (f"ok; agents={n_agents}; inference "
                       "unavailable — runs BLOCK honestly")
                status = HealthStatus.DEGRADED
            elif budget_stopped:
                msg = (f"ok; agents={n_agents}; budget STOPPED "
                       "— runs blocked by control")
                status = HealthStatus.DEGRADED
            else:
                msg = f"ok; agents={n_agents}; inference=available"
                status = HealthStatus.OK
            return ModuleHealth(
                status=status, message=msg,
                details={"initialized": True,
                         "agents": n_agents,
                         "inference_available": inf_ok,
                         "budget_stopped": budget_stopped})
        except Exception as exc:              # noqa: BLE001
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=f"health check failed: {exc}"[:300],
                details={"initialized": True})


__all__ = ["IntelligenceModule"]
