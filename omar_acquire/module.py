"""DataAcquisitionModule — Phase 1.4 acquisition engine integration.

Registers providers, instruments, normalization, quality, freshness,
rate-limiting, storage and provenance services with the CoreEngine.
Zero network calls during startup; provider statuses start as
IMPLEMENTED/UNVERIFIED and only advance through real observed success.

Service names: ``acquisition.engine`` + ``acquisition.*``.
Events: ``acquisition.*``, ``provider.status_changed``, ``data.*``.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from omar_core import (
    DependencyKind,
    DependencySpec,
    HealthStatus,
    ModuleContext,
    ModuleError,
    ModuleHealth,
    ModuleMetadata,
    ServiceLifetime,
)
from omar_core.module import Module

from .errors import AcquireError, AcquisitionDependencyError
from .freshness import FreshnessPolicy, FreshnessTracker
from .http import SafeHttpClient, Transport, UrllibTransport
from .instruments import Instrument, InstrumentRegistry
from .normalization import Normalizer
from .observability import AcquireMonitor
from .orchestration import AcquisitionEngine, AcquisitionRequest, JobReport
from .providers import (
    CoinGeckoProvider,
    EcbProvider,
    FailingProvider,
    FrankfurterProvider,
    MockProvider,
    RateLimitedProvider,
    RssNewsProvider,
    SecEdgarProvider,
    WorldBankProvider,
)
from .providers.base import DataProvider, ProviderConfiguration
from .providers.factory import ProviderFactory
from .providers.registry import ProviderRegistry
from .quality import QualityEngine
from .ratelimit import RateLimiter
from .security import CredentialLoader
from .store import AcquisitionStore
from .provenance import ProvenanceAttacher
from .types import DataCategory, RateLimitSpec


@dataclass(frozen=True)
class ProviderSpec:
    """How to build one provider inside the module."""

    provider_id: str              # must match metadata.provider_id
    builder: Callable[[ProviderConfiguration, Mapping[str, Any]],
                      DataProvider]
    host_suffix: str | None = None   # SSRF host pin for SafeHttpClient
    default_enabled: bool = True     # local test doubles = False


def _client(deps: Mapping[str, Any], host_suffix: str | None) -> SafeHttpClient:
    return SafeHttpClient(
        transport=deps["transport"],
        timeout=float(deps["timeout"]),
        host_suffix=host_suffix,
        default_headers=dict(deps.get("headers") or {}),
    )


def _frankfurter(conf: ProviderConfiguration, deps: Mapping[str, Any]) -> DataProvider:
    return FrankfurterProvider(
        conf, http=_client(deps, ".frankfurter.dev"),
        credentials=deps["credentials"],
    )


def _coingecko(conf: ProviderConfiguration, deps: Mapping[str, Any]) -> DataProvider:
    return CoinGeckoProvider(
        conf, http=_client(deps, ".coingecko.com"),
        credentials=deps["credentials"],
    )


def _worldbank(conf: ProviderConfiguration, deps: Mapping[str, Any]) -> DataProvider:
    return WorldBankProvider(
        conf, http=_client(deps, ".worldbank.org"),
        credentials=deps["credentials"],
    )


def _ecb(conf: ProviderConfiguration, deps: Mapping[str, Any]) -> DataProvider:
    return EcbProvider(
        conf, http=_client(deps, ".ecb.europa.eu"),
        credentials=deps["credentials"],
    )


def _sec_edgar(conf: ProviderConfiguration, deps: Mapping[str, Any]) -> DataProvider:
    return SecEdgarProvider(
        conf, http=_client(deps, ".sec.gov"),
        credentials=deps["credentials"],
    )


def _rss_news(conf: ProviderConfiguration, deps: Mapping[str, Any]) -> DataProvider:
    return RssNewsProvider(
        conf, http=_client(deps, None),
        credentials=deps["credentials"],
    )


def _mock(conf: ProviderConfiguration, deps: Mapping[str, Any]) -> DataProvider:
    return MockProvider(conf, http=_client(deps, None))


def _failing(conf: ProviderConfiguration, deps: Mapping[str, Any]) -> DataProvider:
    return FailingProvider(conf, http=_client(deps, None))


def _ratelimited(conf: ProviderConfiguration, deps: Mapping[str, Any]) -> DataProvider:
    return RateLimitedProvider(conf, http=_client(deps, None))


PROVIDER_SPECS: tuple[ProviderSpec, ...] = (
    ProviderSpec("frankfurter", _frankfurter, ".frankfurter.dev"),
    ProviderSpec("coingecko", _coingecko, ".coingecko.com"),
    ProviderSpec("ecb", _ecb, ".ecb.europa.eu"),
    ProviderSpec("worldbank", _worldbank, ".worldbank.org"),
    ProviderSpec("sec_edgar", _sec_edgar, ".sec.gov"),
    ProviderSpec("rss_news", _rss_news, None),
    # local test doubles — registered but never configured by default
    ProviderSpec("mock", _mock, None, default_enabled=False),
    ProviderSpec("mock-failing", _failing, None, default_enabled=False),
    ProviderSpec("mock-throttled", _ratelimited, None, default_enabled=False),
)

def _build_instrument(d: Mapping[str, Any]) -> Instrument:
    """Config dict -> Instrument (symbol/asset_class required)."""
    return Instrument.create(
        str(d["symbol"]),
        str(d["asset_class"]),
        exchange=str(d.get("exchange", "")),
        market=str(d.get("market", "")),
        name=str(d.get("name", "")),
        quote_currency=str(d.get("quote_currency", "")),
        base_currency=str(d.get("base_currency", "")),
        provider_symbols=dict(d.get("provider_symbols") or {}),
        aliases=tuple(d.get("aliases") or ()),
        metadata=dict(d.get("metadata") or {}),
    )


DEFAULT_THRESHOLDS: dict[DataCategory, float] = {
    DataCategory.MARKET_DATA: 1_800.0,
    DataCategory.NEWS: 900.0,
    DataCategory.MACRO: 10_800.0,
    DataCategory.CALENDAR: 7_200.0,
    DataCategory.FUNDAMENTALS: 43_200.0,
    DataCategory.FILINGS: 10_800.0,
    DataCategory.SHARIAH: 86_400.0,
}


class DataAcquisitionModule(Module):
    """Acquisition engine module (services: ``acquisition.*``)."""

    SERVICE = "acquisition.engine"

    metadata = ModuleMetadata(
        id="data.acquisition",
        name="Data Acquisition Engine",
        version="1.4.0",
        dependencies=(
            DependencySpec(
                name="events",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="publishes acquisition.*/provider.*/data.* events",
            ),
            DependencySpec(
                name="config",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="reads module-scoped settings; conservative defaults",
            ),
            DependencySpec(
                name="data.infrastructure",
                kind=DependencyKind.MODULE,
                required=False,
                reason=(
                    "storage, unified cache and provenance come from the "
                    "Phase 1.3 data module (no duplicate implementations)"
                ),
            ),
        ),
        capabilities=(
            "acquisition.providers:discover",
            "acquisition.pipeline:run",
            "acquisition.instruments:registry",
            "acquisition.freshness:track",
            "acquisition.quality:assess",
            "acquisition.ratelimit:enforce",
            "acquisition.jobs:history",
        ),
        description=(
            "Data acquisition engine: provider registry, universal "
            "instrument model, normalization, data quality, freshness "
            "policies, rate limiting, provenance-backed persistence, "
            "cache-aware 14-stage orchestration and observability."
        ),
    )

    def __init__(
        self,
        *,
        providers: tuple[ProviderSpec, ...] | None = None,
        config: Mapping[str, Any] | None = None,
        transport: Transport | None = None,
    ) -> None:
        self._specs = providers or PROVIDER_SPECS
        self._custom_config = dict(config or {})
        self._transport_override = transport
        self._started = False
        self._init_error = ""
        self._lock = threading.RLock()

        self._registry = ProviderRegistry()
        self._factory = ProviderFactory()
        self._instruments = InstrumentRegistry()
        self._monitor = AcquireMonitor()
        self._limiter = RateLimiter()
        self._freshness = FreshnessTracker()
        # non-strict: the pipeline collects per-record reports and
        # skips invalid records honestly instead of raising
        self._norm = Normalizer(strict=False)
        self._quality = QualityEngine()
        self._store: AcquisitionStore | None = None
        self._provenance: ProvenanceAttacher | None = None
        self._engine: AcquisitionEngine | None = None
        self._providers: list[DataProvider] = []
        self._context: ModuleContext | None = None
        self._cfg: Mapping[str, Any] = {}
        self._credentials: CredentialLoader | None = None

    # ---------------------------------------------------------- lifecycle --
    def initialize(self, context: ModuleContext) -> None:
        # re-entrant: restart-safe (engine may re-init same instance)
        self._context = context
        self._cfg = dict(context.config or {}) | self._custom_config
        with self._lock:
            if self._started:
                self._teardown()
            try:
                self._build(self._cfg)
                self._init_error = ""
                self._started = True
            except (AcquireError, ModuleError) as exc:
                self._init_error = str(exc)
                self._teardown()
                self._emit(
                    "acquisition.module.start_failed",
                    {"error": str(exc)[:300],
                     "code": getattr(exc, "code", "")},
                )
                raise
        self._emit(
            "acquisition.module.started",
            {"providers": len(self._providers),
             "instruments": len(self._instruments)},
        )

    def activate(self) -> None:
        # statuses advance only through observed results — seed as-is
        for p in self._providers:
            self._monitor.set_provider_status(
                p.provider_id, p.health.status
            )
            self._emit("provider.status_changed", {
                "provider_id": p.provider_id,
                "status": p.health.status.value,
                "reason": "module start; no live calls yet",
            })
        self._emit("acquisition.module.activated", {
            "providers": [
                {"id": p.provider_id,
                 "status": p.health.status.value,
                 "usable": p.availability().usable}
                for p in self._providers
            ],
        })

    def suspend(self, reason: str) -> None:
        self._emit("acquisition.module.suspended",
                   {"reason": reason[:120]})

    def resume(self) -> None:
        self._emit("acquisition.module.resumed", {})

    def shutdown(self, reason: str) -> None:
        with self._lock:
            had = self._started
            errors = self._teardown()
            self._emit("acquisition.module.stopped", {
                "reason": reason[:120],
                "had_service": had,
                "errors": errors,
            })

    def health(self) -> ModuleHealth:
        if self._init_error:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error[:300],
                details={"component": "data.acquisition"},
            )
        if not self._started:
            return ModuleHealth(status=HealthStatus.STOPPED)
        snap = self._monitor.snapshot()
        try:
            stale = len(self._freshness.stale_keys())
        except Exception:  # noqa: BLE001
            stale = -1
        details: dict[str, Any] = {
            "providers": {
                p.provider_id: p.health.status.value
                for p in self._providers
            },
            "instruments": len(self._instruments),
            "requests_ok": snap["counters"].get("requests.ok", 0),
            "requests_failed": snap["counters"].get("requests.failed", 0),
            "rate_limited": snap["rate_limited"],
            "conflicts": snap["conflicts"],
            "freshness_stale_keys": stale,
            "cache_hit_rate": snap["cache"]["hit_rate"],
        }
        # module health reflects engine correctness, NOT adapter
        # existence: per-provider statuses live in details and in the
        # provider.status_changed event stream
        return ModuleHealth(
            status=HealthStatus.OK,
            message="acquisition engine running",
            details=details,
        )

    # ------------------------------------------------------------ building --
    def _build(self, cfg: Mapping[str, Any]) -> None:
        timeout = float(cfg.get("http_timeout", 8.0))
        transport: Transport = (
            self._transport_override or UrllibTransport()
        )
        env_cfg = cfg.get("env")
        self._credentials = (
            CredentialLoader(dict(env_cfg)) if env_cfg is not None
            else CredentialLoader()
        )

        # ---- storage + provenance: Phase 1.3 data module (no duplicates)
        repos_svc = None
        prov_svc = None
        if self._context is not None:
            repos_svc = self._context.try_resolve("data.repository")
            prov_svc = self._context.try_resolve("data.provenance")
        if (repos_svc is None or prov_svc is None) and cfg.get(
            "require_data", True
        ):
            raise AcquisitionDependencyError(
                "data module services (data.repository/data.provenance) "
                "are required for acquisition storage/provenance "
                "(register DataInfrastructureModule first, or set "
                "require_data=false for in-memory experiments)"
            )
        if repos_svc is not None:
            self._store = AcquisitionStore(repositories=repos_svc)
            self._store.ensure_schemas()
        if prov_svc is not None:
            self._provenance = ProvenanceAttacher(
                prov_svc, emit=self._emit_safe
            )

        # ---- freshness policies (per-category thresholds)
        self._freshness = FreshnessTracker()
        overrides = dict(cfg.get("freshness_thresholds") or {})
        for cat in DEFAULT_THRESHOLDS:
            ov: dict[str, Any] = {"max_age_seconds": DEFAULT_THRESHOLDS[cat]}
            if cat.value in overrides:
                ov["max_age_seconds"] = float(overrides[cat.value])
            self._freshness.set_policy(
                FreshnessPolicy.for_category(cat, ov)
            )
        # quality can now flag STALE records against the same policies
        # (first-fetch records are exempted in the engine: no prior
        # success yet means "new data", not "stale data")
        self._quality = QualityEngine(freshness=self._freshness)

        # ---- rate limiter: engine global default + per-provider specs
        g = dict(cfg.get("rate_limit") or {})
        global_spec = RateLimitSpec(
            requests=int(g.get("requests", 1000)),
            per_seconds=float(g.get("per_seconds", 1.0)),
            daily_limit=int(g.get("daily_limit", 10_000)),
            concurrency=int(g.get("concurrency", 8)),
            documented=False,
            note="acquisition engine global default",
        )
        self._limiter = RateLimiter(global_spec=global_spec)

        # ---- providers
        deps: dict[str, Any] = {
            "transport": transport,
            "timeout": timeout,
            "credentials": self._credentials,
            "headers": dict(cfg.get("default_headers") or {}),
        }
        self._registry = ProviderRegistry()
        self._factory = ProviderFactory()
        self._providers = []
        provider_cfg: Mapping[str, Any] = cfg.get("providers") or {}

        for spec in self._specs:
            conf_data = provider_cfg.get(spec.provider_id)
            if conf_data is None and not spec.default_enabled:
                continue
            conf = ProviderConfiguration.from_config(
                dict(conf_data or {})
            )
            p = spec.builder(conf, deps)
            if conf.rate_limit is not None:
                self._limiter.configure(p.provider_id, conf.rate_limit)
            else:
                self._limiter.configure(
                    p.provider_id, p.metadata.rate_limit
                )
            self._factory.register(spec.provider_id, type(p))
            self._registry.register(p)
            self._providers.append(p)

        self._registry.on_status_change(self._on_provider_status)

        # ---- instruments: config first (user intent wins), then
        # persisted rows only when not already registered
        for entry in cfg.get("instruments") or []:
            inst = _build_instrument(dict(entry))
            self._instruments.register(inst)
            if self._store is not None:
                self._store.save_instrument(inst)
        if self._store is not None:
            for row in self._store.load_instruments():
                raw = row.get("payload")
                try:
                    d = json.loads(raw) if isinstance(raw, str) else dict(raw)
                except (TypeError, ValueError):
                    continue
                if not d or not d.get("symbol"):
                    continue
                iid = str(
                    d.get("instrument_id")
                    or _build_instrument(d).instrument_id
                )
                if self._instruments.get(iid) is None:
                    self._instruments.import_dicts([d])

        # ---- engine
        cache = None
        if self._context is not None:
            cache = self._context.try_resolve("data.cache")
        self._engine = AcquisitionEngine(
            registry=self._registry,
            instruments=self._instruments,
            normalizer=self._norm,
            quality=self._quality,
            freshness=self._freshness,
            limiter=self._limiter,
            monitor=self._monitor,
            store=self._store,
            cache=cache,
            provenance=self._provenance,
            emit=self._emit_safe,
        )
        self._engine.load_freshness()

        self._register_services()

    def _teardown(self) -> list[str]:
        errors: list[str] = []
        self._started = False
        try:
            if self._engine is not None:
                self._engine.cancel()
        except Exception as exc:  # noqa: BLE001 - best effort
            errors.append(str(exc))
        return errors

    def _register_services(self) -> None:
        assert self._context is not None
        ctx = self._context
        ctx.register(
            self.SERVICE,
            lambda: self._engine,
            lifetime=ServiceLifetime.SINGLETON,
            interface=AcquisitionEngine,
            metadata={"purpose": "14-stage acquisition pipeline"},
        )
        ctx.register(
            "acquisition.registry",
            lambda: self._registry,
            lifetime=ServiceLifetime.SINGLETON,
            interface=ProviderRegistry,
            metadata={"purpose": "provider discovery/status"},
        )
        ctx.register(
            "acquisition.factory",
            lambda: self._factory,
            lifetime=ServiceLifetime.SINGLETON,
            interface=ProviderFactory,
        )
        ctx.register(
            "acquisition.instruments",
            lambda: self._instruments,
            lifetime=ServiceLifetime.SINGLETON,
            interface=InstrumentRegistry,
        )
        ctx.register(
            "acquisition.monitor",
            lambda: self._monitor,
            lifetime=ServiceLifetime.SINGLETON,
            interface=AcquireMonitor,
        )
        ctx.register(
            "acquisition.freshness",
            lambda: self._freshness,
            lifetime=ServiceLifetime.SINGLETON,
            interface=FreshnessTracker,
        )
        ctx.register(
            "acquisition.limiter",
            lambda: self._limiter,
            lifetime=ServiceLifetime.SINGLETON,
            interface=RateLimiter,
        )
        if self._store is not None:
            ctx.register(
                "acquisition.store",
                lambda: self._store,
                lifetime=ServiceLifetime.SINGLETON,
                interface=AcquisitionStore,
                metadata={"purpose": "normalized record persistence"},
            )
        if self._provenance is not None:
            ctx.register(
                "acquisition.provenance",
                lambda: self._provenance,
                lifetime=ServiceLifetime.SINGLETON,
                interface=ProvenanceAttacher,
                metadata={"purpose": "omar_data provenance adapter"},
            )

    # ------------------------------------------------------------- helpers --
    def _emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        if self._context is not None:
            try:
                self._context.emit(topic, dict(payload))
            except Exception:  # noqa: BLE001 - events must not break init
                pass

    def _emit_safe(self, topic: str, payload: Mapping[str, Any]) -> None:
        self._emit(topic, payload)

    def _on_provider_status(
        self, provider_id: str, status: Any
    ) -> None:
        self._monitor.set_provider_status(provider_id, status)
        self._emit("provider.status_changed", {
            "provider_id": provider_id,
            "status": status.value if hasattr(status, "value") else str(status),
        })

    # ------------------------------------------------------------------ API --
    @property
    def engine(self) -> AcquisitionEngine:
        if self._engine is None:
            raise AcquireError(
                "acquisition engine not initialized",
                code="MODULE_NOT_READY",
            )
        return self._engine

    @property
    def registry(self) -> ProviderRegistry:
        return self._registry

    @property
    def instruments(self) -> InstrumentRegistry:
        return self._instruments

    @property
    def monitor(self) -> AcquireMonitor:
        return self._monitor

    @property
    def store(self) -> AcquisitionStore | None:
        return self._store

    @property
    def freshness(self) -> FreshnessTracker:
        return self._freshness

    @property
    def limiter(self) -> RateLimiter:
        return self._limiter

    @property
    def providers(self) -> list[DataProvider]:
        return list(self._providers)

    def register_instrument(self, inst: Instrument) -> Instrument:
        out = self._instruments.register(inst)
        if self._store is not None:
            self._store.save_instrument(out)
        return out

    def acquire(
        self, request: AcquisitionRequest | Mapping[str, Any]
    ) -> JobReport:
        """Convenience: run a single request through the pipeline."""
        if isinstance(request, Mapping):
            cat = DataCategory(str(request.get("category", "")))
            instrument = None
            iid = request.get("instrument_id") or request.get("instrument")
            if iid:
                instrument = self._instruments.resolve(str(iid))
            request = AcquisitionRequest(
                category=cat,
                instrument=instrument,
                query=dict(request.get("query") or {}),
                start=str(request.get("start", "")),
                end=str(request.get("end", "")),
                interval=str(request.get("interval", "1d")),
                provider_id=str(request.get("provider_id", "")),
                force=bool(request.get("force", False)),
            )
        return self.engine.run([request])

    def status_report(self) -> dict[str, Any]:
        return self._registry.status_report()

    def metrics(self) -> dict[str, Any]:
        return self._monitor.snapshot()


__all__ = [
    "DataAcquisitionModule",
    "ProviderSpec",
    "PROVIDER_SPECS",
    "DEFAULT_THRESHOLDS",
]
