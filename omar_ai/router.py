"""Model Router: task/complexity/quality/capability/cost/health aware.

Routing never happens *silently*: every decision produces a
:class:`~omar_ai.types.RouteDecision` (recorded by the monitor and
attached to each result), and any fallback execution is flagged
``degraded`` when the serving model's quality tier or estimated cost
class differs from the primary's — visible to the caller and emitted
as an event. Policies can forbid fallback entirely
(``allow_fallback=False``).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .errors import NoCandidateError, RoutingError
from .types import (
    ChatRequest,
    Complexity,
    QualityTier,
    RouteDecision,
    TaskType,
)


@dataclass(frozen=True)
class RoutePolicy:
    """User/system routing policy (config-driven)."""

    prefer: str = "balanced"          # balanced | cost | quality | latency
    allow_fallback: bool = True
    allowed_models: tuple[str, ...] = ()       # empty = all
    allowed_providers: tuple[str, ...] = ()    # empty = all
    max_cost_per_request_usd: float | None = None
    #: task[.complexity] -> "provider/model" explicit assignments.
    assignments: Mapping[str, str] = field(default_factory=dict)
    #: quality tier -> "provider/model" preference order.
    tier_models: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    weights: Mapping[str, float] = field(
        default_factory=lambda: {
            "quality": 1.0, "cost": 1.0, "latency": 0.6, "health": 1.0
        }
    )

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "RoutePolicy":
        tier_models = {
            str(k): tuple(v) for k, v in (cfg.get("tier_models") or {}).items()
        }
        return cls(
            prefer=str(cfg.get("prefer", "balanced")),
            allow_fallback=bool(cfg.get("allow_fallback", True)),
            allowed_models=tuple(cfg.get("allowed_models", ()) or ()),
            allowed_providers=tuple(cfg.get("allowed_providers", ()) or ()),
            max_cost_per_request_usd=(
                float(cfg["max_cost_per_request_usd"])
                if cfg.get("max_cost_per_request_usd") is not None
                else None
            ),
            assignments=dict(cfg.get("assignments", {}) or {}),
            tier_models=tier_models,
            weights={**{
                "quality": 1.0, "cost": 1.0, "latency": 0.6, "health": 1.0
            }, **dict(cfg.get("weights", {}) or {})},
        )


@dataclass(frozen=True)
class Candidate:
    provider_id: str
    model: str
    quality_tier: QualityTier
    score: float
    estimated_cost_usd: float | None
    avg_latency_ms: float
    reason_parts: tuple[str, ...] = ()


class ModelRouter:
    """Chooses provider/model per request policy; builds fallback chains."""

    def __init__(
        self,
        policy: RoutePolicy | None = None,
        *,
        latency_lookup: Callable[[str, str], float | None] | None = None,
        budget_lookup: Callable[[], Mapping[str, Any]] | None = None,
    ) -> None:
        self.policy = policy or RoutePolicy()
        self._latency_lookup = latency_lookup
        self._budget_lookup = budget_lookup
        self._lock = threading.RLock()
        #: model id -> quality tier (registered by the service from
        #: config; default STANDARD so unannotated models are honest).
        self._model_tiers: dict[str, QualityTier] = {}
        self._model_costs: dict[str, float] = {}   # est. USD per request

    # -- annotations -----------------------------------------------------
    def annotate_model(
        self,
        model: str,
        *,
        tier: QualityTier | None = None,
        est_cost_usd: float | None = None,
    ) -> None:
        with self._lock:
            if tier is not None:
                self._model_tiers[model] = tier
            if est_cost_usd is not None:
                self._model_costs[model] = est_cost_usd

    def tier_of(self, model: str) -> QualityTier:
        with self._lock:
            return self._model_tiers.get(model, QualityTier.STANDARD)

    # -- candidate collection -------------------------------------------
    def _collect(self, request: ChatRequest, registry: Any) -> list[Candidate]:
        policy = self.policy
        budget = dict(self._budget_lookup() or {}) if self._budget_lookup else {}
        budget_blocked = bool(budget.get("stopped"))
        candidates: list[Candidate] = []
        for provider in registry.all():
            pid = provider.metadata.id
            if policy.allowed_providers and pid not in policy.allowed_providers:
                continue
            ok, reason = provider.available()
            if not ok:
                continue
            for model_info in provider.metadata.models:
                model = model_info.id
                if policy.allowed_models and model not in policy.allowed_models:
                    continue
                if model in budget.get("blocked_models", ()):
                    continue
                # Capability filter: JSON schema requests need support.
                if request.json_schema is not None:
                    from .providers.base import ProviderCapability

                    if not model_info.supports(
                        ProviderCapability.JSON_SCHEMA
                    ) and not model_info.supports(
                        ProviderCapability.JSON_OBJECT
                    ):
                        continue
                if budget_blocked:
                    continue
                tier = self.tier_of(model)
                est = self._estimate_cost(model_info, request)
                if (
                    policy.max_cost_per_request_usd is not None
                    and est is not None
                    and est > policy.max_cost_per_request_usd
                ):
                    continue
                latency = 0.0
                if self._latency_lookup is not None:
                    value = self._latency_lookup(pid, model)
                    latency = float(value or 0.0)
                score, parts = self._score(
                    tier=tier,
                    est_cost=est,
                    latency=latency,
                    request=request,
                    policy=policy,
                )
                candidates.append(
                    Candidate(
                        provider_id=pid,
                        model=model,
                        quality_tier=tier,
                        score=score,
                        estimated_cost_usd=est,
                        avg_latency_ms=latency,
                        reason_parts=tuple(parts),
                    )
                )
        return candidates

    @staticmethod
    def _estimate_cost(model_info: Any, request: ChatRequest) -> float | None:
        """Rough per-request cost using mid-size assumptions."""
        in_price = model_info.input_per_mtok
        out_price = model_info.output_per_mtok
        if in_price is None or out_price is None:
            return None
        # Assume ~800 input tokens and ~500 output tokens for planning.
        return (800 * in_price + 500 * out_price) / 1_000_000.0

    @staticmethod
    def _score(
        *,
        tier: QualityTier,
        est_cost: float | None,
        latency: float,
        request: ChatRequest,
        policy: RoutePolicy,
    ) -> tuple[float, list[str]]:
        """Higher is better. Weights shift with ``policy.prefer``."""
        w = dict(policy.weights)
        if policy.prefer == "cost":
            w["cost"] *= 2.0
            w["quality"] *= 0.5
        elif policy.prefer == "quality":
            w["quality"] *= 2.0
            w["cost"] *= 0.5
        elif policy.prefer == "latency":
            w["latency"] *= 2.0

        # Adequacy model: a tier that *meets* the demand scores 1.0, so
        # cost (not gold-plating) breaks ties at the required level.
        #   LOW  -> economy is enough   → cheapest wins
        #   MEDIUM -> standard required → standard vs premium on cost
        #   HIGH -> premium required    → quality wins
        tier_value = {
            QualityTier.ECONOMY: 0.34,
            QualityTier.STANDARD: 0.67,
            QualityTier.PREMIUM: 1.0,
        }[tier]
        demand = {
            Complexity.LOW: 0.34,
            Complexity.MEDIUM: 0.67,
            Complexity.HIGH: 1.0,
        }[request.complexity]
        if request.task_type in (TaskType.REASON, TaskType.RESEARCH):
            # Research/reasoning bump the demand one notch (capped).
            demand = min(1.0, demand * 1.4)
        elif request.task_type in (TaskType.CLASSIFY, TaskType.EXTRACT):
            # Simple mechanical tasks never need premium.
            demand = min(demand, 0.34)
        quality_component = (
            1.0 if tier_value >= demand else tier_value / max(demand, 0.01)
        )

        # Cost component: cheaper is better (normalized loosely; the
        # 0.1 USD scale keeps cost from outweighing an adequacy gap).
        cost_component = (
            1.0 - min(1.0, (est_cost or 0.0) / 0.1)
            if est_cost is not None
            else 0.5
        )
        # Latency component: faster is better (5s scale).
        latency_component = 1.0 - min(1.0, latency / 5000.0)

        score = (
            w["quality"] * quality_component
            + w["cost"] * cost_component
            + w["latency"] * latency_component
        )
        parts = [
            f"tier={tier.value}",
            f"quality={quality_component:.2f}",
            f"cost={cost_component:.2f}",
            f"latency={latency_component:.2f}",
            f"prefer={policy.prefer}",
        ]
        return score, parts

    # -- routing ---------------------------------------------------------
    def route(
        self, request: ChatRequest, registry: Any
    ) -> tuple[RouteDecision, list[Candidate]]:
        """Pick a primary + ordered fallback chain.

        Raises :class:`NoCandidateError` when nothing qualifies (with
        reasons — never silently substitutes an unqualified model).
        """
        policy = self.policy

        # 1) Explicit model selection (still validated).
        if request.model:
            return self._route_explicit(request, registry)

        # 2) Task/complexity assignment table (config): "task.complexity"
        #    or "task" keys mapping to "provider/model".
        assignment_key = (
            f"{request.task_type.value}.{request.complexity.value}"
        )
        assigned = (
            policy.assignments.get(assignment_key)
            or policy.assignments.get(request.task_type.value)
        )
        if assigned:
            decision = self._decision_from_assignment(request, assigned,
                                                      policy, registry)
            if decision is not None:
                candidates = self._collect(request, registry)
                return decision, candidates

        # 3) Scored candidates.
        candidates = self._collect(request, registry)
        if not candidates:
            raise NoCandidateError(
                "no provider/model satisfies the current policy, "
                "capabilities, availability and budget constraints",
                context={
                    "task_type": request.task_type.value,
                    "complexity": request.complexity.value,
                    "json_schema": request.json_schema is not None,
                    "allowed_models": list(policy.allowed_models),
                    "allowed_providers": list(policy.allowed_providers),
                },
            )
        candidates.sort(
            key=lambda c: (-c.score, c.provider_id, c.model)
        )
        primary = candidates[0]
        chain = tuple(
            (c.provider_id, c.model) for c in candidates[1:]
        )
        reason = (
            f"scored selection ({primary.score:.3f}): "
            + ", ".join(primary.reason_parts)
        )
        decision = RouteDecision(
            provider_id=primary.provider_id,
            model=primary.model,
            quality_tier=primary.quality_tier,
            reason=reason,
            fallback_chain=chain if policy.allow_fallback else (),
            estimated_cost_usd=primary.estimated_cost_usd,
            candidates_considered=len(candidates),
        )
        return decision, candidates

    def _route_explicit(
        self, request: ChatRequest, registry: Any
    ) -> tuple[RouteDecision, list[Candidate]]:
        policy = self.policy
        model = request.model or ""
        if policy.allowed_models and model not in policy.allowed_models:
            raise RoutingError(
                f"explicit model {model!r} is not in allowed_models",
                context={"model": model,
                         "allowed": list(policy.allowed_models)},
            )
        if request.provider:
            if (
                policy.allowed_providers
                and request.provider not in policy.allowed_providers
            ):
                raise RoutingError(
                    f"provider {request.provider!r} not allowed",
                    context={"provider": request.provider},
                )
            try:
                provider = registry.get(request.provider)
            except Exception as exc:
                raise RoutingError(
                    f"requested provider {request.provider!r}: {exc}",
                    context={"provider": request.provider},
                ) from exc
            info = provider.metadata.model(model)
            if info is None:
                raise RoutingError(
                    f"provider {request.provider!r} does not host "
                    f"model {model!r}",
                    context={"provider": request.provider, "model": model},
                )
        else:
            found = registry.find_model(model)
            if found is None:
                raise NoCandidateError(
                    f"explicit model {model!r} not found in any "
                    "registered provider",
                    context={"model": model, "registered": registry.ids()},
                )
            provider, info = found
        if policy.allowed_models and model not in policy.allowed_models:
            raise RoutingError(
                f"model {model!r} not allowed", context={"model": model}
            )
        tier = self.tier_of(model)
        est = self._estimate_cost(info, request)
        candidates = self._collect(request, registry)
        decision = RouteDecision(
            provider_id=provider.metadata.id,
            model=model,
            quality_tier=tier,
            reason="explicit model selection by caller",
            fallback_chain=tuple(
                (c.provider_id, c.model)
                for c in candidates
                if c.model != model
            ) if policy.allow_fallback else (),
            estimated_cost_usd=est,
            candidates_considered=len(candidates),
        )
        return decision, candidates

    def _decision_from_assignment(
        self,
        request: ChatRequest,
        assigned: str,
        policy: RoutePolicy,
        registry: Any,
    ) -> RouteDecision | None:
        """Resolve ``"provider/model"`` or bare ``"model"`` assignment."""
        if "/" in assigned:
            pid, model = assigned.split("/", 1)
        else:
            pid, model = "", assigned
        if pid:
            if policy.allowed_providers and pid not in policy.allowed_providers:
                return None
            try:
                provider = registry.get(pid)
            except Exception:
                return None
            info = provider.metadata.model(model)
            if info is None:
                return None
        else:
            found = registry.find_model(model)
            if found is None:
                return None
            provider, info = found
        if policy.allowed_models and model not in policy.allowed_models:
            return None
        est = self._estimate_cost(info, request)
        if (
            policy.max_cost_per_request_usd is not None
            and est is not None
            and est > policy.max_cost_per_request_usd
        ):
            return None
        candidates = self._collect(request, registry)
        return RouteDecision(
            provider_id=provider.metadata.id,
            model=model,
            quality_tier=self.tier_of(model),
            reason=f"task assignment ({assigned})",
            fallback_chain=tuple(
                (c.provider_id, c.model) for c in candidates
            ) if policy.allow_fallback else (),
            estimated_cost_usd=est,
            candidates_considered=len(candidates),
        )

    def fallback_decision(
        self,
        primary: RouteDecision,
        failed_model: str,
        candidates: list[Candidate],
        *,
        failure_reason: str,
        failed_provider: str | None = None,
    ) -> RouteDecision | None:
        """Next candidate after a failure — degraded when tier differs.

        ``failed_provider``/``failed_model`` identify the candidate that
        just failed (it must not be retried as its own fallback).
        """
        if not self.policy.allow_fallback:
            return None
        fp = failed_provider if failed_provider is not None else primary.provider_id
        remaining = [
            c for c in candidates
            if not (c.provider_id == fp and c.model == failed_model)
        ]
        remaining.sort(key=lambda c: (-c.score, c.provider_id, c.model))
        for cand in remaining:
            degraded = cand.quality_tier != primary.quality_tier
            cost_changed = (
                cand.estimated_cost_usd is not None
                and primary.estimated_cost_usd is not None
                and abs(cand.estimated_cost_usd - primary.estimated_cost_usd)
                > max(0.01, primary.estimated_cost_usd * 0.5)
            )
            if cost_changed:
                degraded = True
            return RouteDecision(
                provider_id=cand.provider_id,
                model=cand.model,
                quality_tier=cand.quality_tier,
                reason=(
                    f"fallback after {failed_model} failure: "
                    f"{failure_reason}"
                ),
                fallback_chain=tuple(
                    (c.provider_id, c.model) for c in remaining[1:]
                ),
                estimated_cost_usd=cand.estimated_cost_usd,
                degraded=degraded,
                used_fallback=True,
                candidates_considered=len(remaining),
            )
        return None


__all__ = ["Candidate", "ModelRouter", "RoutePolicy"]
