"""AIIntelligenceModule — the official AI subsystem integration point.

Real Phase 1.1 integration only: ``initialize(context)`` builds the
component graph and registers every service through the
ModuleContext's ServiceRegistry (official ownership), events flow on
the shared EventBus with redaction, configuration comes from the
module-scoped config subtree, and ``health()`` reports through the
core health rollup. No second core, no ModuleContext bypass, no shared
global state — each engine owns its own module instance.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping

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

from .cache import CachePolicy, ResponseCache
from .context import ContextManager, ContextPolicy
from .cost import BudgetConfig, BudgetController
from .errors import AIConfigurationError, AIError
from .observability import AIMonitor, safe_event_payload
from .prompts import PromptManager
from .providers.registry import ProviderRegistry, build_default_registry
from .redaction import redact
from .reliability import RetryPolicy
from .router import ModelRouter, RoutePolicy
from .service import InferenceService
from .tokens import UsageTracker
from .types import QualityTier

SERVICE_IDS = (
    "ai.inference",
    "ai.providers",
    "ai.router",
    "ai.prompts",
    "ai.context",
    "ai.budget",
    "ai.cache",
    "ai.monitor",
    "ai.orchestration",
)


class AIIntelligenceModule(Module):
    """Owns the AI Intelligence Core lifecycle for one engine."""

    metadata = ModuleMetadata(
        id="ai.intelligence",
        name="AI Intelligence Core",
        version="1.2.0",
        dependencies=(
            DependencySpec(
                name="events",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="publishes ai.* lifecycle and inference events",
            ),
            DependencySpec(
                name="config",
                kind=DependencyKind.SERVICE,
                required=False,
                reason=(
                    "reads module-scoped settings; falls back to "
                    "conservative built-in defaults"
                ),
            ),
        ),
        capabilities=(
            "ai.inference:complete",
            "ai.inference:stream",
            "ai.inference:structured",
            "ai.context:conversation",
            "ai.prompts:render",
            "ai.budget:status",
            "ai.orchestration:collaborate",
        ),
        description=(
            "Provider architecture, GPT-6 Astra integration, model "
            "routing, prompt/context/structured-output intelligence, "
            "budget & cost controls, reliability guard rails, caching, "
            "multi-model collaboration and observability."
        ),
    )

    def __init__(self) -> None:
        # The manager constructs modules with NO arguments (discovery
        # instantiates ``obj()``); the context arrives in initialize().
        self._context: ModuleContext | None = None
        self._lock = threading.RLock()
        # Component graph (rebuilt on every initialize, dropped on
        # shutdown — restart gets fresh state, no cross-run leakage).
        self._registry: ProviderRegistry | None = None
        self._router: ModelRouter | None = None
        self._budget: BudgetController | None = None
        self._cache: ResponseCache | None = None
        self._monitor: AIMonitor | None = None
        self._prompts: PromptManager | None = None
        self._contexts: ContextManager | None = None
        self._usage: UsageTracker | None = None
        self._service: InferenceService | None = None
        self._orchestrator: Any = None
        self._init_error: str = ""

    # -- helpers ---------------------------------------------------------
    @property
    def inference(self) -> InferenceService:
        """The inference facade (raises when the module is not started)."""
        if self._service is None:
            raise ModuleError(
                "AI inference service not available (module not started)",
                context={"module": self.metadata.id},
            )
        return self._service

    def _ctx(self) -> ModuleContext:
        if self._context is None:
            raise ModuleError(
                "AI module context not available (initialize not called)",
                context={"module": self.metadata.id},
            )
        return self._context

    def _emit(self, event: str, payload: Mapping[str, Any]) -> None:
        """Publish on the shared EventBus with secret redaction."""
        if self._context is None:
            return  # pre-initialize: nothing to emit on yet
        self._context.emit(event, safe_event_payload(payload))

    def _cfg(self) -> dict[str, Any]:
        return dict(self._ctx().config or {})

    # -- lifecycle -------------------------------------------------------
    def initialize(self, context: ModuleContext) -> None:
        """Build the component graph and register official services."""
        self._context = context
        with self._lock:
            if self._service is not None:
                # Re-entrant contract: a second initialize without an
                # intervening shutdown rebuilds from scratch.
                self._teardown(errors_out=None)
            try:
                self._build(self._cfg())
                self._init_error = ""
            except AIError as exc:
                self._init_error = str(exc)
                self._teardown(errors_out=None)
                self._emit(
                    "ai.inference.start_failed",
                    {"error": str(exc)[:300],
                     "code": getattr(exc, "code", "")},
                )
                raise
        self._emit(
            "ai.inference.started",
            {
                "providers": (
                    list(self._registry.ids()) if self._registry else []
                ),
                "budget_usd": (
                    self._budget.config.global_limit_usd
                    if self._budget else 0.0
                ),
            },
        )

    def activate(self) -> None:
        self._emit(
            "ai.inference.activated",
            {"providers": (
                list(self._registry.ids()) if self._registry else []
            )},
        )

    def suspend(self, reason: str) -> None:
        self._emit("ai.inference.suspended", {"reason": str(reason)[:120]})

    def resume(self) -> None:
        self._emit("ai.inference.resumed", {})

    def shutdown(self, reason: str) -> None:
        with self._lock:
            errors: list[str] = []
            had_service = self._service is not None
            self._teardown(errors_out=errors)
            self._emit(
                "ai.inference.stopped",
                {"reason": str(reason)[:120],
                 "had_service": had_service,
                 "errors": errors},
            )

    def _teardown(self, errors_out: list[str] | None) -> None:
        errors: list[str] = []
        if self._registry is not None:
            try:
                self._registry.close()
            except Exception as exc:  # noqa: BLE001 - teardown must finish
                errors.append(f"provider close: {type(exc).__name__}: {exc}")
        self._registry = None
        self._router = None
        self._budget = None
        self._cache = None
        self._monitor = None
        self._prompts = None
        self._contexts = None
        self._usage = None
        self._service = None
        self._orchestrator = None
        if errors_out is not None:
            errors_out.extend(errors)

    # -- component graph -------------------------------------------------
    def _build(self, cfg: Mapping[str, Any]) -> None:
        with self._lock:
            # ---- config (conservative defaults; module scope only) ----
            try:
                budget_cfg = BudgetConfig.from_config(dict(cfg.get("budget", {})))
                cache_cfg = CachePolicy.from_config(dict(cfg.get("cache", {})))
                ctx_cfg = ContextPolicy.from_config(dict(cfg.get("context", {})))
                route_cfg = RoutePolicy.from_config(dict(cfg.get("routing", {})))
            except (TypeError, ValueError, KeyError) as exc:
                raise AIConfigurationError(
                    f"invalid module configuration: {exc}",
                    context={"module": self.metadata.id, "error": str(exc)},
                ) from exc
            retry_cfg = dict(cfg.get("retry", {}))
            breaker_cfg = dict(cfg.get("breaker", {}))
            rate_limit = cfg.get("rate_limit_per_minute")
            prompt_cfg = dict(cfg.get("prompts", {}))

            latency_table: dict[str, float] = {}
            emit = self._emit

            # ---- core components --------------------------------------
            self._budget = BudgetController(budget_cfg, emit=emit)
            self._cache = ResponseCache(cache_cfg, emit=emit)
            self._monitor = AIMonitor(
                max_logs=int(cfg.get("max_logs", 1000)),
                log_content=bool(cfg.get("log_content", False)),
                emit=emit,
            )
            self._prompts = PromptManager(
                max_chars=int(prompt_cfg.get("max_chars", 60_000)),
                emit=emit,
            )
            self._contexts = ContextManager(ctx_cfg, emit=emit)
            self._usage = UsageTracker()

            # ---- providers (configuration-driven; nothing implicit) ----
            self._registry = build_default_registry()
            provider_cfgs = list(cfg.get("providers", []) or [])
            for raw in provider_cfgs:
                pcfg = dict(raw)
                kind = pcfg.pop("kind", None)
                if not kind:
                    raise AIConfigurationError(
                        "each provider entry requires a 'kind' "
                        "(mock | astra)",
                        context={"entry_keys": sorted(raw)
                                 if isinstance(raw, Mapping) else []},
                    )
                try:
                    self._registry.create(str(kind), pcfg)
                except AIError:
                    raise
                except Exception as exc:
                    raise AIConfigurationError(
                        f"failed to create provider kind {kind!r}: {exc}",
                        context={"kind": str(kind)},
                    ) from exc

            # ---- router (annotated from provider metadata + config) ----
            model_tiers = {
                str(k): QualityTier(str(v))
                for k, v in dict(cfg.get("model_tiers", {})).items()
            }

            def latency_lookup(pid: str, model: str) -> float | None:
                return latency_table.get(f"{pid}/{model}")

            def budget_lookup() -> dict[str, Any]:
                assert self._budget is not None
                snap = self._budget.snapshot()
                return {
                    "stopped": bool(snap["stopped"]),
                    "blocked_models": (),
                }

            self._router = ModelRouter(
                route_cfg,
                latency_lookup=latency_lookup,
                budget_lookup=budget_lookup,
            )
            for pid in self._registry.ids():
                provider = self._registry.get(pid)
                for info in provider.metadata.models:
                    tier = model_tiers.get(info.id)
                    est: float | None = None
                    if info.input_per_mtok is not None:
                        est = (
                            800 * info.input_per_mtok
                            + 500 * (info.output_per_mtok or 0.0)
                        ) / 1_000_000.0
                    self._router.annotate_model(
                        info.id, tier=tier, est_cost_usd=est
                    )

            # ---- the facade -------------------------------------------
            self._service = InferenceService(
                registry=self._registry,
                router=self._router,
                budget=self._budget,
                cache=self._cache,
                monitor=self._monitor,
                prompts=self._prompts,
                contexts=self._contexts,
                usage=self._usage,
                retry_policy=RetryPolicy(
                    max_attempts=int(retry_cfg.get("max_attempts", 3)),
                    base_delay=float(retry_cfg.get("base_delay", 0.5)),
                    max_delay=float(retry_cfg.get("max_delay", 8.0)),
                    jitter=float(retry_cfg.get("jitter", 0.1)),
                ),
                breaker_config=breaker_cfg,
                dedup_enabled=bool(cfg.get("dedup_enabled", True)),
                rate_limit_per_minute=(
                    int(rate_limit) if rate_limit else None
                ),
                emit=emit,
                latency_table=latency_table,
            )

            # ---- multi-model collaboration ----------------------------
            from .orchestration import (
                CollaborationOrchestrator,
                ModelRole,
                PipelineBudget,
                RoleAssignment,
            )

            assignments: dict[ModelRole, RoleAssignment] = {}
            for role_name, target in dict(cfg.get("roles", {}) or {}).items():
                try:
                    role = ModelRole(str(role_name))
                except ValueError:
                    continue  # unknown role names ignored (documented)
                target_s = str(target)
                if "/" in target_s:
                    pid, model = target_s.split("/", 1)
                else:
                    pid, model = "", target_s
                assignments[role] = RoleAssignment(role, pid, model)

            self._orchestrator = CollaborationOrchestrator(
                assignments=assignments,
                budget=PipelineBudget.from_config(
                    dict(cfg.get("pipeline", {}))
                ),
                infer=self._service.complete,
                emit=emit,
            )

            # ---- register official services (ownership = this module) --
            self._register_services()

            # ---- provider availability snapshot (never fatal) ---------
            try:
                degraded = [
                    pid for pid in self._registry.ids()
                    if not self._registry.get(pid).available()[0]
                ]
                if degraded:
                    self._emit(
                        "ai.providers.degraded",
                        {"providers": degraded,
                         "reason": "initial availability check"},
                    )
            except Exception as exc:  # noqa: BLE001 - never block startup
                self._emit(
                    "ai.providers.health_error",
                    {"error": redact({"e": str(exc)})["e"][:200]},
                )

    def _register_services(self) -> None:
        assert self._registry is not None
        assert self._router is not None
        assert self._budget is not None
        assert self._cache is not None
        assert self._monitor is not None
        assert self._prompts is not None
        assert self._contexts is not None
        assert self._service is not None
        assert self._orchestrator is not None

        reg = self._ctx().register
        reg("ai.inference", lambda: self._require("service"),
            lifetime=ServiceLifetime.SINGLETON,
            interface=InferenceService,
            metadata={"purpose": "audited inference facade"})
        reg("ai.providers", lambda: self._require("registry"),
            lifetime=ServiceLifetime.SINGLETON,
            interface=ProviderRegistry,
            metadata={"purpose": "provider architecture & discovery"})
        reg("ai.router", lambda: self._require("router"),
            lifetime=ServiceLifetime.SINGLETON,
            interface=ModelRouter,
            metadata={"purpose": "model routing"})
        reg("ai.prompts", lambda: self._require("prompts"),
            lifetime=ServiceLifetime.SINGLETON,
            interface=PromptManager,
            metadata={"purpose": "prompt templates & versioning"})
        reg("ai.context", lambda: self._require("contexts"),
            lifetime=ServiceLifetime.SINGLETON,
            interface=ContextManager,
            metadata={"purpose": "conversation/task context"})
        reg("ai.budget", lambda: self._require("budget"),
            lifetime=ServiceLifetime.SINGLETON,
            interface=BudgetController,
            metadata={"purpose": "token & cost intelligence"})
        reg("ai.cache", lambda: self._require("cache"),
            lifetime=ServiceLifetime.SINGLETON,
            interface=ResponseCache,
            metadata={"purpose": "response cache"})
        reg("ai.monitor", lambda: self._require("monitor"),
            lifetime=ServiceLifetime.SINGLETON,
            interface=AIMonitor,
            metadata={"purpose": "metrics, logs, correlation"})
        reg("ai.orchestration", lambda: self._require("orchestrator"),
            lifetime=ServiceLifetime.SINGLETON,
            metadata={"purpose": "multi-model collaboration"})

    def _require(self, which: str) -> Any:
        mapping = {
            "service": self._service,
            "registry": self._registry,
            "router": self._router,
            "prompts": self._prompts,
            "contexts": self._contexts,
            "budget": self._budget,
            "cache": self._cache,
            "monitor": self._monitor,
            "orchestrator": self._orchestrator,
        }
        value = mapping.get(which)
        if value is None:
            raise ModuleError(
                f"AI component {which!r} unavailable "
                "(module not initialized)",
                context={"module": self.metadata.id, "component": which},
            )
        return value

    # -- health ----------------------------------------------------------
    def health(self) -> ModuleHealth:
        """Aggregated module health for the core rollup.

        Never raises: any inspection error degrades to DEGRADED with
        the error recorded (external-provider trouble must not take
        the engine down).
        """
        if self._service is None:
            return ModuleHealth(
                status=(
                    HealthStatus.UNKNOWN
                    if not self._init_error
                    else HealthStatus.DEGRADED
                ),
                message=self._init_error or "not initialized",
                details={"module": self.metadata.id},
            )
        try:
            status = self._service.status()
            providers = status["providers"]
            healthy = sum(1 for p in providers.values() if p["available"])
            total = len(providers)
            stopped = bool(status["budget"]["stopped"])
            breakers_open = [
                pid for pid, state in status["breakers"].items()
                if state == "open"
            ]

            if stopped:
                return ModuleHealth(
                    status=HealthStatus.DEGRADED,
                    message="budget emergency stop active",
                    details={
                        "providers_available": healthy,
                        "providers_total": total,
                        "breakers": status["breakers"],
                    },
                )
            if total == 0:
                return ModuleHealth(
                    status=HealthStatus.DEGRADED,
                    message=(
                        "no AI provider configured or available "
                        "(configure providers or set OPENAI_API_KEY)"
                    ),
                    details={"providers_available": 0, "providers_total": 0},
                )
            if healthy == 0 or breakers_open:
                return ModuleHealth(
                    status=HealthStatus.DEGRADED,
                    message=(
                        "all providers unavailable"
                        if healthy == 0
                        else f"providers open-circuit: {breakers_open}"
                    ),
                    details={
                        "providers_available": healthy,
                        "providers_total": total,
                        "breakers": status["breakers"],
                    },
                )
            return ModuleHealth(
                status=HealthStatus.OK,
                message=f"{healthy}/{total} providers available",
                details={
                    "providers_available": healthy,
                    "providers_total": total,
                    "breakers": status["breakers"],
                    "cache_hit_rate": status["monitor"]["cache"]["hit_rate"],
                    "requests_total": status["monitor"]["requests_total"],
                    "budget_spent_usd": status["budget"]["daily_spend_usd"],
                },
            )
        except Exception as exc:  # noqa: BLE001 - health must never raise
            return ModuleHealth(
                status=HealthStatus.DEGRADED,
                message=f"health inspection failed: "
                        f"{type(exc).__name__}: {str(exc)[:160]}",
                details={"module": self.metadata.id},
            )


__all__ = ["AIIntelligenceModule", "SERVICE_IDS"]
