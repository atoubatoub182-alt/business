"""``research.engine`` — screening, research objects, orchestration
and report generation (Group E).

DAG position: depends on analysis, market, news and finance
services at execution time (all optional except data persistence;
missing services become explicit UNEVALUABLE steps).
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

from .objects import ResearchObjectService
from .orchestrator import ResearchOrchestrator
from .reports import ReportService
from .screening import ScreeningService
from .store import ResearchStore

SERVICE_SCREENING = "research.screening"
SERVICE_OBJECTS = "research.objects"
SERVICE_ORCHESTRATOR = "research.orchestrator"
SERVICE_REPORTS = "research.reports"


class ResearchModule(Module):
    metadata = ModuleMetadata(
        id="research.engine",
        name="Research Engine",
        version="1.0.0",
        api_version="1.0",
        description=(
            "Composable AND/OR/NOT screening with explainable "
            "pass/fail/unevaluable outcomes, evidence-based Shariah "
            "screen, research objects, workflow orchestration and "
            "14-section report generation."),
        critical=False,
        dependencies=(
            DependencySpec(name="data.infrastructure",
                           kind=DependencyKind.MODULE, required=True,
                           reason="research persistence"),
            DependencySpec(name="analysis.engine",
                           kind=DependencyKind.MODULE, required=False,
                           reason="fundamentals/valuation inputs"),
            DependencySpec(name="market.data",
                           kind=DependencyKind.MODULE, required=False,
                           reason="price history"),
            DependencySpec(name="news.intelligence",
                           kind=DependencyKind.MODULE, required=False,
                           reason="event context"),
            DependencySpec(name="finance.core",
                           kind=DependencyKind.MODULE, required=False,
                           reason="instrument identity"),
            DependencySpec(name="background",
                           kind=DependencyKind.MODULE, required=False,
                           reason="async workflow submission"),
            DependencySpec(name="evidence.truth",
                           kind=DependencyKind.MODULE, required=False,
                           reason="report provenance claims"),
            DependencySpec(name="memory.knowledge",
                           kind=DependencyKind.MODULE, required=False,
                           reason="report facts"),
        ),
        capabilities=(
            "research.screening:evaluate",
            "research.screening:shariah",
            "research.orchestrator:run",
            "research.reports:build",
            "research.objects:create",
        ),
        tags=("research", "screening", "reports", "phase2"),
    )

    def __init__(self) -> None:
        self._context: Any = None
        self._store: ResearchStore | None = None
        self._screening: ScreeningService | None = None
        self._objects: ResearchObjectService | None = None
        self._orchestrator: ResearchOrchestrator | None = None
        self._reports: ReportService | None = None
        self._initialized = False
        self._init_error = ""

    def initialize(self, context: Any) -> None:
        self._context = context
        self._init_error = ""
        try:
            repos = context.resolve("data.repository")
            self._store = ResearchStore(repos, namespace="research")
            self._store.ensure_schemas()
            self._screening = ScreeningService()
            self._objects = ResearchObjectService(self._store)
            self._orchestrator = ResearchOrchestrator(
                self._store, context=context)
            self._orchestrator.register_default_workflows()
            background = context.try_resolve("background.engine")
            if background is not None:
                self._orchestrator.bind_background(background)
            self._reports = ReportService(
                self._store,
                claims=context.try_resolve("claims.registry"),
                facts=context.try_resolve(
                    "memory.fact_repository"))
            for name, instance, iface, purpose in (
                (SERVICE_SCREENING, self._screening,
                 ScreeningService, "composable explainable screens"),
                (SERVICE_OBJECTS, self._objects,
                 ResearchObjectService, "notes and theses"),
                (SERVICE_ORCHESTRATOR, self._orchestrator,
                 ResearchOrchestrator, "research workflows"),
                (SERVICE_REPORTS, self._reports, ReportService,
                 "14-section reports"),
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
            self._context.emit("research.module.activated",
                               {"module": self.metadata.id})
        except Exception:                     # noqa: BLE001
            pass

    def suspend(self, reason: str) -> None:
        try:
            self._context.emit("research.module.suspended",
                               {"reason": reason})
        except Exception:                     # noqa: BLE001
            pass

    def resume(self) -> None:
        pass

    def shutdown(self, reason: str) -> None:
        self._initialized = False

    def health(self) -> ModuleHealth:
        if not self._initialized or self._store is None:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error or "not initialized",
                details={"initialized": False})
        try:
            runs = len(self._store.list_runs(limit=1))
            reports = len(self._store.list_reports(limit=1))
            return ModuleHealth(
                status=HealthStatus.OK,
                message=f"ok; runs={runs} reports={reports}",
                details={"initialized": True, "runs": runs,
                         "reports": reports})
        except Exception as exc:              # noqa: BLE001
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=f"health check failed: {exc}"[:300],
                details={"initialized": True})


__all__ = ["ResearchModule"]
