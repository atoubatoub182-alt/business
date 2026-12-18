"""InferenceService — the audited facade tying all AI components together.

Flow of one ``complete()`` call::

    route (no I/O) ─► cache lookup (unless require_fresh)
        ─► budget pre-check (miss only) ─► in-flight dedup
        ─► circuit breaker + rate limiter + retry/backoff
        ─► provider.complete()
        ─► structured parse/repair (schema requests)
        ─► usage + cost record (budget thresholds/alerts)
        ─► cache store ─► monitor log ─► AIResult

Every step is observable (correlation id, route decision, cost,
latency) and every failure is typed. Nothing here is silent: fallback
flags, estimated usage, unpriced cost and repaired outputs all surface
as warnings on the result.
"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Any, Callable, Iterator, Mapping

from .cache import ResponseCache
from .context import ContextManager
from .cost import BudgetController
from .errors import (
    AIError,
    FallbackExhaustedError,
    RequestCancelledError,
    StructuredOutputError,
)
from .observability import AIMonitor, RequestLog
from .prompts import PromptManager
from .providers.base import AIProvider, ProviderCapability
from .reliability import (
    CancellationToken,
    CircuitBreaker,
    RequestDeduplicator,
    Retrier,
    RetryPolicy,
    SlidingWindowRateLimiter,
    dedup_payload,
)
from .router import Candidate, ModelRouter, RoutePolicy
from .structured import OutputParser, validate_json_schema
from .tokens import UsageTracker, UsageRecord, estimate_messages
from .types import (
    AIResult,
    ChatRequest,
    CostEstimate,
    ProviderResponse,
    RouteDecision,
    StreamChunk,
    StructuredResult,
    TaskType,
    Usage,
    UsageSource,
)


class StreamHandle:
    """Iterator over chunks that exposes the final result when done."""

    def __init__(self, chunks: Iterator[StreamChunk],
                 result_holder: dict[str, AIResult]) -> None:
        self._chunks = chunks
        self._result_holder = result_holder

    def __iter__(self) -> Iterator[StreamChunk]:
        return self._chunks

    @property
    def result(self) -> AIResult | None:
        """Available after the stream is fully consumed."""
        return self._result_holder.get("result")


class InferenceService:
    """Single entry point for AI inference with full guard rails."""

    def __init__(
        self,
        *,
        registry: Any,
        router: ModelRouter,
        budget: BudgetController,
        cache: ResponseCache,
        monitor: AIMonitor,
        prompts: PromptManager,
        contexts: ContextManager,
        usage: UsageTracker,
        retry_policy: RetryPolicy | None = None,
        breaker_config: Mapping[str, Any] | None = None,
        dedup_enabled: bool = True,
        rate_limit_per_minute: int | None = None,
        max_response_chars: int = 200_000,
        sleep: Callable[[float], None] = time.sleep,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        latency_table: dict[str, float] | None = None,
    ) -> None:
        self.registry = registry
        self.router = router
        self.budget = budget
        self.cache = cache
        self.monitor = monitor
        self.prompts = prompts
        self.contexts = contexts
        self.usage = usage
        self._retry_policy = retry_policy or RetryPolicy()
        self._breaker_cfg = dict(breaker_config or {})
        self._dedup = RequestDeduplicator(enabled=dedup_enabled)
        self._rate_limit_per_minute = rate_limit_per_minute
        self._max_response_chars = int(max_response_chars)
        self._sleep = sleep
        self._emit = emit
        self._lock = threading.RLock()
        self._breakers: dict[str, CircuitBreaker] = {}
        self._limiters: dict[str, SlidingWindowRateLimiter] = {}
        #: Shared "pid/model" -> last latency table (also feeds the
        #: router's latency-aware scoring).
        self._latency: dict[str, float] = (
            latency_table if latency_table is not None else {}
        )

    # -- per-provider reliability handles --------------------------------
    def _breaker(self, provider_id: str) -> CircuitBreaker:
        with self._lock:
            brk = self._breakers.get(provider_id)
            if brk is None:
                brk = CircuitBreaker(
                    failure_threshold=int(
                        self._breaker_cfg.get("failure_threshold", 5)
                    ),
                    recovery_seconds=float(
                        self._breaker_cfg.get("recovery_seconds", 30.0)
                    ),
                )
                self._breakers[provider_id] = brk
            return brk

    def _limiter(self, provider_id: str) -> SlidingWindowRateLimiter | None:
        if not self._rate_limit_per_minute:
            return None
        with self._lock:
            lim = self._limiters.get(provider_id)
            if lim is None:
                lim = SlidingWindowRateLimiter(
                    self._rate_limit_per_minute, 60.0
                )
                self._limiters[provider_id] = lim
            return lim

    def breaker_states(self) -> dict[str, str]:
        with self._lock:
            return {
                pid: brk.state.value for pid, brk in self._breakers.items()
            }

    # -- cost helpers ----------------------------------------------------
    def _cost_for(
        self, provider: AIProvider, model: str, usage: Usage
    ) -> CostEstimate:
        estimate = self.budget.estimate(model, usage)
        if estimate.priced:
            return estimate
        # Fall back to the provider's declared price card (from verified
        # metadata) and remember it for future estimates.
        card = provider.default_price_card(model)
        if card and card.get("input_per_mtok") is not None:
            from .types import PriceCard

            price = PriceCard(
                input_per_mtok=card.get("input_per_mtok"),
                output_per_mtok=card.get("output_per_mtok"),
                cached_input_per_mtok=card.get("cached_input_per_mtok"),
            )
            if price.known:
                self.budget.set_price(model, price)
                return self.budget.estimate(model, usage)
        return estimate

    def estimate_request_cost(self, request: ChatRequest) -> CostEstimate | None:
        """Best-effort pre-flight cost estimate (None if unroutable)."""
        try:
            decision, _ = self.router.route(request, self.registry)
        except AIError:
            return None
        provider = self.registry.get(decision.provider_id)
        # Assume mid-size usage for planning: 800 in / 500 out.
        probe = Usage(
            input_tokens=800, output_tokens=500,
            source=UsageSource.ESTIMATED,
        )
        return self._cost_for(provider, decision.model, probe)

    # -- cache key -------------------------------------------------------
    def _cache_key(
        self, request: ChatRequest, decision: RouteDecision
    ) -> str:
        provider = self.registry.get(decision.provider_id)
        return ResponseCache.make_key(
            provider=decision.provider_id,
            model=decision.model,
            provider_version=provider.metadata.adapter_version,
            messages=[m.as_dict() for m in request.messages],
            params=dict(request.params),
            namespace=request.namespace,
            json_schema=dict(request.json_schema)
            if request.json_schema else None,
        )

    # -- structured repair ----------------------------------------------
    def _repair_fn(
        self, request: ChatRequest, decision: RouteDecision
    ) -> Callable[[str, list[str]], str]:
        def repair(raw_text: str, errors: list[str]) -> str:
            from .structured import OutputParser as _OP

            instruction = _OP.repair_instruction(errors)
            repair_request = replace(
                request,
                messages=tuple(request.messages)
                + (
                    type(request.messages[0]).user(  # Message.user
                        f"{instruction}\n\nPrevious reply:\n{raw_text[:4000]}"
                    ),
                ),
                require_fresh=True,   # never serve a repair from cache
                metadata={
                    **dict(request.metadata),
                    "repair_attempt": True,
                    "repair_of": request.correlation_id,
                },
            )
            # Repair is a full guarded execution (budget applies).
            result = self._execute(
                repair_request,
                decision,
                allow_structured=False,
                is_repair=True,
            )
            return result.text

        return repair

    # -- public API ------------------------------------------------------
    def complete(self, request: ChatRequest) -> AIResult:
        """Full guarded completion (see module docstring for the flow)."""
        # Deny-first: stop/limit checks BEFORE any routing so a stopped
        # budget surfaces as a typed budget error (not "no candidates").
        self.budget.enforce_precheck()
        decision, candidates = self.router.route(request, self.registry)
        self.monitor.record_route(
            decision.as_dict(), request.correlation_id
        )
        if self._emit:
            self._emit("ai.request.started", {
                "correlation_id": request.correlation_id,
                "provider": decision.provider_id,
                "model": decision.model,
                "task_type": request.task_type.value,
                "namespace": request.namespace,
            })
        key = self._cache_key(request, decision)

        # 1) Cache (freshness-required requests skip it entirely).
        if not request.require_fresh:
            cached = self.cache.get(key, namespace=request.namespace)
            if cached is not None:
                return self._finish_cached(request, decision, cached)

        # 2) Budget pre-check (cache misses only — hits cost nothing).
        est = decision.estimated_cost_usd
        self.budget.enforce_precheck(
            estimated_max_usd=est, model=decision.model
        )

        # 3) Dedup: join identical in-flight requests.
        payload = dedup_payload(
            provider=decision.provider_id,
            model=decision.model,
            messages=[m.as_dict() for m in request.messages],
            params=dict(request.params),
            json_schema=dict(request.json_schema)
            if request.json_schema else None,
            namespace=request.namespace,
        )
        dkey = self._dedup.key_for(payload)
        is_owner, future = self._dedup.begin(dkey)
        if not is_owner:
            joined = future.result()  # wait for the owner's outcome
            if isinstance(joined, BaseException):
                raise joined
            self.monitor.record_request(
                self.monitor.build_log(
                    correlation_id=request.correlation_id,
                    provider=joined.provider_id,
                    model=joined.model,
                    task_type=request.task_type.value,
                    namespace=request.namespace,
                    latency_ms=0.0,
                    usage=joined.usage,
                    cost_usd=0.0,
                    cached=True,
                    status="ok",
                    prompt_text=request.prompt_text,
                    route_reason="dedup-join",
                )
            )
            if self._emit:
                self._emit("ai.request.deduplicated", {
                    "correlation_id": request.correlation_id,
                    "joined_correlation_id": joined.correlation_id,
                })
            return replace(
                joined,
                correlation_id=request.correlation_id,
                cached=True,
                warnings=joined.warnings + ("joined identical in-flight request",),
            )
        try:
            result = self._execute(request, decision,
                                   allow_structured=True)
            self._dedup.finish(dkey, result=result)
            return result
        except BaseException as exc:
            self._dedup.finish(dkey, error=exc)
            raise

    def _execute(
        self,
        request: ChatRequest,
        decision: RouteDecision,
        *,
        allow_structured: bool,
        is_repair: bool = False,
    ) -> AIResult:
        """Route-with-fallback execution of one request."""
        primary = decision
        current = decision
        attempts: list[str] = []
        last_error: BaseException | None = None
        chain = [primary] + [
            RouteDecision(
                provider_id=pid,
                model=model,
                quality_tier=self.router.tier_of(model),
                reason="fallback chain member",
            )
            for pid, model in primary.fallback_chain
        ]
        # For explicit/assignment routes the chain lives in fallback_chain.
        seen: set[tuple[str, str]] = set()
        while current is not None:
            ident = (current.provider_id, current.model)
            if ident in seen:
                break
            seen.add(ident)
            attempts.append(f"{ident[0]}/{ident[1]}")
            # Deny-first budget check per attempt (covers repair passes
            # and any path entering _execute without a prior check).
            # Placed outside the provider try so budget errors are
            # never mistaken for provider failures.
            self.budget.enforce_precheck(
                estimated_max_usd=current.estimated_cost_usd,
                model=current.model,
            )
            try:
                response = self._call_provider(request, current)
            except RequestCancelledError:
                self._log_failure(request, current, "cancelled",
                                  "REQUEST_CANCELLED")
                if self._emit:
                    self._emit("ai.request.cancelled", {
                        "correlation_id": request.correlation_id,
                    })
                raise
            except Exception as exc:  # noqa: BLE001 - normalised below
                last_error = exc
                code = getattr(exc, "code", type(exc).__name__)
                self._log_failure(request, current, "error", str(code))
                if self._emit:
                    self._emit("ai.request.failed", {
                        "correlation_id": request.correlation_id,
                        "provider": current.provider_id,
                        "model": current.model,
                        "error": str(code),
                        "message": str(exc)[:300],
                    })
                # Decide: fallback or fail. Candidates already attempted
                # (including the primary) are excluded — a failed
                # candidate can never be its own fallback.
                available = [
                    c
                    for c in chain_to_candidates(chain, primary)
                    if (c.provider_id, c.model) not in seen
                ]
                nxt = self.router.fallback_decision(
                    primary,
                    current.model,
                    available,
                    failure_reason=str(code),
                    failed_provider=current.provider_id,
                )
                if nxt is None:
                    if len(chain) <= 1:
                        raise
                    raise FallbackExhaustedError(
                        f"all fallback candidates failed: "
                        + ", ".join(attempts)
                        + f" (last: {exc})",
                        context={
                            "attempts": attempts,
                            "last_error": str(exc)[:300],
                            "correlation_id": request.correlation_id,
                        },
                    ) from exc
                if self._emit:
                    self._emit("ai.route.fallback", {
                        "correlation_id": request.correlation_id,
                        "from_model": current.model,
                        "to_model": nxt.model,
                        "to_provider": nxt.provider_id,
                        "degraded": nxt.degraded,
                        "reason": str(code),
                    })
                current = nxt
                continue
            return self._finalize(
                request, current, response,
                allow_structured=allow_structured,
                is_repair=is_repair,
                attempts=tuple(attempts),
            )
        # Unreachable when chain non-empty; defensive.
        raise FallbackExhaustedError(
            "fallback chain exhausted",
            context={"attempts": attempts,
                     "correlation_id": request.correlation_id},
        )

    def _call_provider(
        self, request: ChatRequest, decision: RouteDecision
    ) -> ProviderResponse:
        provider = self.registry.get(decision.provider_id)
        breaker = self._breaker(decision.provider_id)
        limiter = self._limiter(decision.provider_id)

        def on_retry(attempt: int, exc: BaseException, delay: float) -> None:
            if self._emit:
                self._emit("ai.request.retry", {
                    "correlation_id": request.correlation_id,
                    "provider": decision.provider_id,
                    "attempt": attempt,
                    "delay_seconds": round(delay, 3),
                    "error": str(exc)[:200],
                })

        retrier = Retrier(
            policy=self._retry_policy,
            breaker=breaker,
            limiter=limiter,
            sleep=self._sleep,
            on_retry=on_retry,
        )

        def call() -> ProviderResponse:
            token = request.cancel_token
            if token is not None:
                token.raise_if_cancelled(
                    {"correlation_id": request.correlation_id}
                )
            return provider.complete(request)

        response = retrier.run(
            call,
            context={
                "provider": decision.provider_id,
                "correlation_id": request.correlation_id,
            },
        )
        # Circuit health side-effect: provider-level failure recording.
        return response

    def _finalize(
        self,
        request: ChatRequest,
        decision: RouteDecision,
        response: ProviderResponse,
        *,
        allow_structured: bool,
        is_repair: bool,
        attempts: tuple[str, ...],
    ) -> AIResult:
        usage = response.usage
        warnings: list[str] = []
        if not usage.is_actual:
            warnings.append(
                "token usage estimated (provider did not report usage)"
            )
        if decision.used_fallback and decision.degraded:
            warnings.append(
                f"served by fallback {decision.provider_id}/"
                f"{decision.model}: quality or cost class changed"
            )
        if not response.text:
            warnings.append("provider returned empty text")

        cost = self._cost_for(
            self.registry.get(decision.provider_id),
            decision.model,
            usage,
        )
        if not cost.priced:
            warnings.append(
                f"cost unknown: no price card for {decision.model!r} "
                "(request counted as unpriced)"
            )

        # Budget accounting BEFORE structured repair so any repair pass
        # is itself subject to the live budget (deny-first, no bypass).
        self.budget.record(
            model=decision.model,
            usage=usage,
            cost=cost,
            request_id=response.correlation_id or request.correlation_id,
        )

        structured: Mapping[str, Any] | None = response.structured
        repaired = False
        if request.json_schema is not None and allow_structured:
            parser = OutputParser(
                repair_fn=self._repair_fn(request, decision)
                if not is_repair
                else None
            )
            try:
                parsed = parser.parse(
                    response.text,
                    request.json_schema,
                    correlation_id=request.correlation_id,
                    allow_repair=not is_repair,
                )
                structured = parsed.data
                repaired = parsed.repaired
                if repaired:
                    warnings.append("structured output needed one repair pass")
                if not parsed.valid:
                    warnings.append(
                        "structured output failed schema validation: "
                        + "; ".join(parsed.schema_errors[:3])
                    )
            except StructuredOutputError as exc:
                warnings.append(f"structured parsing failed: {exc}")
                structured = None

        # Response size guard (warn only — never silently truncate).
        if len(response.text) > self._max_response_chars:
            warnings.append(
                f"response length {len(response.text)} exceeds "
                f"configured max {self._max_response_chars}"
            )

        result = AIResult(
            text=response.text,
            provider_id=decision.provider_id,
            model=decision.model,
            route=decision,
            usage=usage,
            cost=cost,
            latency_ms=response.latency_ms,
            cached=False,
            correlation_id=request.correlation_id,
            structured=structured,
            warnings=tuple(warnings),
        )

        # Cache store (never for repairs/freshness-required; sensitive
        # namespaces are rejected by the cache itself).
        if not request.require_fresh and not is_repair:
            self.cache.put(
                self._cache_key(request, decision),
                result,
                namespace=request.namespace,
            )

        self._record_usage(request, decision, usage, cost, result)
        if self._emit:
            self._emit("ai.request.completed", {
                "correlation_id": request.correlation_id,
                "provider": decision.provider_id,
                "model": decision.model,
                "latency_ms": round(response.latency_ms, 3),
                "cost_usd": cost.usd,
                "cached": False,
                "repaired": repaired,
                "warnings": list(result.warnings),
            })
        return result

    def _finish_cached(
        self, request: ChatRequest, decision: RouteDecision, cached: AIResult
    ) -> AIResult:
        zero = Usage(0, 0, source=UsageSource.ESTIMATED)
        result = replace(
            cached,
            correlation_id=request.correlation_id,
            cached=True,
            latency_ms=0.0,
            warnings=cached.warnings + ("served from cache",),
        )
        self.monitor.record_request(
            self.monitor.build_log(
                correlation_id=request.correlation_id,
                provider=result.provider_id,
                model=result.model,
                task_type=request.task_type.value,
                namespace=request.namespace,
                latency_ms=0.0,
                usage=zero,
                cost_usd=0.0,
                cached=True,
                status="ok",
                prompt_text=request.prompt_text,
                response_text=result.text,
                route_reason="cache-hit",
            )
        )
        if self._emit:
            self._emit("ai.request.completed", {
                "correlation_id": request.correlation_id,
                "provider": result.provider_id,
                "model": result.model,
                "latency_ms": 0.0,
                "cost_usd": 0.0,
                "cached": True,
                "warnings": list(result.warnings),
            })
        return result

    def _record_usage(
        self,
        request: ChatRequest,
        decision: RouteDecision,
        usage: Usage,
        cost: CostEstimate,
        result: AIResult,
    ) -> None:
        self.usage.record(
            UsageRecord(
                correlation_id=request.correlation_id,
                provider=decision.provider_id,
                model=decision.model,
                task_type=request.task_type.value,
                namespace=request.namespace,
                usage=usage,
                cost_usd=cost.usd,
                latency_ms=result.latency_ms,
                cached=False,
                timestamp=time.time(),
            )
        )
        key = f"{decision.provider_id}/{decision.model}"
        with self._lock:
            self._latency[key] = result.latency_ms
        self.monitor.record_request(
            self.monitor.build_log(
                correlation_id=request.correlation_id,
                provider=decision.provider_id,
                model=decision.model,
                task_type=request.task_type.value,
                namespace=request.namespace,
                latency_ms=result.latency_ms,
                usage=usage,
                cost_usd=cost.usd,
                cached=False,
                status="ok",
                prompt_text=request.prompt_text,
                response_text=result.text,
                route_reason=decision.reason,
                used_fallback=decision.used_fallback,
                degraded=decision.degraded,
            )
        )
        self.monitor.mark_cache_miss()

    def _log_failure(
        self, request: ChatRequest, decision: RouteDecision,
        status: str, error_code: str,
    ) -> None:
        self.monitor.record_request(
            self.monitor.build_log(
                correlation_id=request.correlation_id,
                provider=decision.provider_id,
                model=decision.model,
                task_type=request.task_type.value,
                namespace=request.namespace,
                latency_ms=0.0,
                usage=Usage(0, 0),
                cost_usd=None,
                cached=False,
                status=status,
                error_code=error_code,
                prompt_text=request.prompt_text,
            )
        )

    # -- streaming -------------------------------------------------------
    def stream(self, request: ChatRequest) -> StreamHandle:
        """Stream a completion; usage/cost recorded at stream end."""
        self.budget.enforce_precheck()
        decision, _candidates = self.router.route(request, self.registry)
        self.monitor.record_route(
            decision.as_dict(), request.correlation_id
        )
        self.budget.enforce_precheck(
            estimated_max_usd=decision.estimated_cost_usd,
            model=decision.model,
        )
        provider = self.registry.get(decision.provider_id)
        holder: dict[str, AIResult] = {}
        started = time.time()

        def generate() -> Iterator[StreamChunk]:
            parts: list[str] = []
            usage: Usage | None = None
            try:
                for chunk in provider.stream(request):
                    if chunk.usage is not None:
                        usage = chunk.usage
                    if chunk.delta:
                        parts.append(chunk.delta)
                    yield chunk
            except RequestCancelledError:
                self._log_failure(request, decision, "cancelled",
                                  "REQUEST_CANCELLED")
                raise
            except Exception as exc:  # noqa: BLE001
                self._log_failure(
                    request, decision, "error",
                    str(getattr(exc, "code", type(exc).__name__)),
                )
                if self._emit:
                    self._emit("ai.request.failed", {
                        "correlation_id": request.correlation_id,
                        "provider": decision.provider_id,
                        "model": decision.model,
                        "error": str(getattr(exc, "code", "")),
                        "stream": True,
                    })
                raise
            text = "".join(parts)
            latency = (time.time() - started) * 1000.0
            if usage is None:
                usage = Usage(
                    input_tokens=estimate_messages(request.messages),
                    output_tokens=max(1, len(text) // 4),
                    source=UsageSource.ESTIMATED,
                )
            cost = self._cost_for(provider, decision.model, usage)
            warnings = []
            if not usage.is_actual:
                warnings.append("stream usage estimated")
            if not cost.priced:
                warnings.append("cost unknown (no price card)")
            result = AIResult(
                text=text,
                provider_id=decision.provider_id,
                model=decision.model,
                route=decision,
                usage=usage,
                cost=cost,
                latency_ms=latency,
                cached=False,
                correlation_id=request.correlation_id,
                warnings=tuple(warnings),
            )
            self.budget.record(
                model=decision.model, usage=usage, cost=cost,
                request_id=request.correlation_id,
            )
            self._record_usage(request, decision, usage, cost, result)
            if not request.require_fresh:
                self.cache.put(
                    self._cache_key(request, decision), result,
                    namespace=request.namespace,
                )
            if self._emit:
                self._emit("ai.request.completed", {
                    "correlation_id": request.correlation_id,
                    "provider": decision.provider_id,
                    "model": decision.model,
                    "latency_ms": round(latency, 3),
                    "cost_usd": cost.usd,
                    "stream": True,
                    "cached": False,
                })
            holder["result"] = result

        return StreamHandle(generate(), holder)

    def structured(
        self, request: ChatRequest, schema: Mapping[str, Any]
    ) -> tuple[AIResult, StructuredResult]:
        """Convenience: request + validate + return typed result."""
        stamped = replace(request, json_schema=schema)
        result = self.complete(stamped)
        if result.structured is not None:
            data = dict(result.structured)
            valid = not validate_json_schema(data, schema)
            from .structured import OutputParser as _OP

            envelope = _OP._extract_envelope(data, schema)
            typed = StructuredResult(
                data=data,
                valid=valid,
                confidence=envelope["confidence"],
                evidence=envelope["evidence"],
                warnings=envelope["warnings"],
                missing=envelope["missing"],
                uncertainty=envelope["uncertainty"],
                raw_text=result.text,
            )
        else:
            parser = OutputParser()
            typed = parser.parse(
                result.text, schema,
                correlation_id=result.correlation_id,
                allow_repair=False,
            )
        return result, typed

    # -- status ----------------------------------------------------------
    def status(self) -> dict[str, Any]:
        return {
            "providers": {
                pid: {
                    "available": provider.available()[0],
                    "reason": provider.available()[1],
                    "models": list(provider.metadata.model_ids),
                    "verification": provider.metadata.verification,
                }
                for pid in self.registry.ids()
                for provider in [self.registry.get(pid)]
            },
            "breakers": self.breaker_states(),
            "budget": self.budget.snapshot(),
            "cache": self.cache.snapshot(),
            "monitor": self.monitor.snapshot(),
            "usage": self.usage.totals(),
            "dedup_inflight": self._dedup.inflight_count,
            "prompts": {
                "templates": list(self.prompts.ids()),
            },
            "contexts": self.contexts.snapshot(),
        }


def chain_to_candidates(
    chain: list[RouteDecision], primary: RouteDecision
) -> list[Candidate]:
    """Convert a route chain into Candidate objects for fallback choice."""
    out: list[Candidate] = []
    for idx, d in enumerate(chain):
        out.append(
            Candidate(
                provider_id=d.provider_id,
                model=d.model,
                quality_tier=d.quality_tier,
                # Preserve chain order in fallback_decision's sort.
                score=float(len(chain) - idx),
                estimated_cost_usd=d.estimated_cost_usd,
                avg_latency_ms=0.0,
            )
        )
    return out


__all__ = ["InferenceService", "StreamHandle"]
