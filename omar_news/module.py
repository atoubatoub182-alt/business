"""``news.intelligence`` — news/event intelligence (Group D).

Pipeline: normalize → dedup → entities → sentiment → event
taxonomy (confirmed/rumor) → clustering → alerts → coverage.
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

from .service import NewsService
from .store import NewsStore

SERVICE_NEWS = "news.intelligence"
SERVICE_SOURCES = "news.sources"
SERVICE_ALERTS = "news.alerts"
SERVICE_COVERAGE = "news.coverage"


class NewsModule(Module):
    metadata = ModuleMetadata(
        id="news.intelligence",
        name="News Intelligence",
        version="1.0.0",
        api_version="1.0",
        description=(
            "News ingestion with dedup, entity extraction, "
            "sentiment, event taxonomy with confirmed-vs-rumor "
            "classes, clustering/timeline, coverage and alerts."),
        critical=False,
        dependencies=(
            DependencySpec(name="data.infrastructure",
                           kind=DependencyKind.MODULE, required=True,
                           reason="news persistence"),
            DependencySpec(name="finance.core",
                           kind=DependencyKind.MODULE, required=False,
                           reason="entity→instrument linkage"),
            DependencySpec(name="data.acquisition",
                           kind=DependencyKind.MODULE, required=False,
                           reason="provider result interop"),
        ),
        capabilities=(
            "news.intelligence:ingest", "news.intelligence:search",
            "news.sources:register", "news.alerts:rules",
            "news.coverage:report",
        ),
        tags=("news", "events", "phase2"),
    )

    def __init__(self) -> None:
        self._context: Any = None
        self._store: NewsStore | None = None
        self._news: NewsService | None = None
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
            self._store = NewsStore(repos, namespace="news")
            self._store.ensure_schemas()
            instruments = context.try_resolve("finance.instruments")
            self._news = NewsService(
                self._store, instruments=instruments,
                emit=self._emit)
            for name, instance, iface, purpose in (
                (SERVICE_NEWS, self._news, NewsService,
                 "ingest/search/timeline/archive"),
                (SERVICE_SOURCES, self._news.sources,
                 type(self._news.sources), "source registration"),
                (SERVICE_ALERTS, self._news.alerts,
                 type(self._news.alerts), "alert rules"),
                (SERVICE_COVERAGE, self._news.coverage,
                 type(self._news.coverage), "coverage reports"),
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
        self._emit("news.module.activated",
                   {"module": self.metadata.id})

    def suspend(self, reason: str) -> None:
        self._emit("news.module.suspended", {"reason": reason})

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
            items = self._store.count_items()
            sources = len(self._store.list_sources())
            return ModuleHealth(
                status=HealthStatus.OK,
                message=f"ok; items={items} sources={sources}",
                details={"initialized": True, "items": items,
                         "sources": sources})
        except Exception as exc:              # noqa: BLE001
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=f"health check failed: {exc}"[:300],
                details={"initialized": True})


__all__ = ["NewsModule"]
