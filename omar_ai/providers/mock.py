"""Scriptable mock provider — deterministic, zero network.

Used by tests and explicitly-configured offline development. It is
**never** registered by default: production configuration must opt in
(``{"kind": "mock"}``), so mock outputs can never be mistaken for real
model results.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import deque
from typing import Any, Callable, Iterator, Sequence

from ..errors import ProviderError, ProviderTimeoutError
from ..types import (
    ChatRequest,
    ProviderResponse,
    StreamChunk,
    Usage,
    UsageSource,
)
from .base import (
    AIProvider,
    HealthStatus,
    ModelInfo,
    ProviderCapability,
    ProviderHealth,
    ProviderMetadata,
)

DEFAULT_MODELS = (
    ModelInfo(
        id="mock-standard",
        display_name="Mock Standard",
        context_window=32_000,
        max_output_tokens=4_096,
        capabilities=(
            ProviderCapability.CHAT,
            ProviderCapability.STREAMING,
            ProviderCapability.JSON_OBJECT,
            ProviderCapability.JSON_SCHEMA,
        ),
        input_per_mtok=0.5,
        output_per_mtok=1.0,
        cached_input_per_mtok=0.1,
        notes="deterministic mock — not a real model",
    ),
    ModelInfo(
        id="mock-premium",
        display_name="Mock Premium",
        context_window=128_000,
        max_output_tokens=8_192,
        capabilities=(
            ProviderCapability.CHAT,
            ProviderCapability.STREAMING,
            ProviderCapability.JSON_OBJECT,
            ProviderCapability.JSON_SCHEMA,
            ProviderCapability.REASONING_EFFORT,
        ),
        reasoning_efforts=("low", "medium", "high"),
        input_per_mtok=5.0,
        output_per_mtok=15.0,
        cached_input_per_mtok=0.5,
        notes="deterministic mock — not a real model",
    ),
    ModelInfo(
        id="mock-economy",
        display_name="Mock Economy",
        context_window=8_000,
        max_output_tokens=1_024,
        capabilities=(ProviderCapability.CHAT,),
        input_per_mtok=0.1,
        output_per_mtok=0.2,
        notes="deterministic mock — not a real model",
    ),
)


class MockProvider(AIProvider):
    """Provider with fully scriptable behaviour.

    Behaviour knobs (all injectable in tests):

    * ``scripted`` — queue of texts returned in order (last repeats).
    * ``handler``  — ``fn(request) -> str`` for custom responses.
    * ``fail_times`` / ``fail_with`` — fail the next N calls.
    * ``delay_seconds`` — sleep per call (timeout tests use 0 + fakes).
    * ``stream_chunks`` — chunks for streaming (default: split text).
    """

    def __init__(
        self,
        provider_id: str = "mock",
        *,
        models: Sequence[ModelInfo] = DEFAULT_MODELS,
        scripted: Sequence[str] | None = None,
        handler: Callable[[ChatRequest], str] | None = None,
        fail_times: int = 0,
        fail_with: Exception | None = None,
        delay_seconds: float = 0.0,
        stream_chunks: Sequence[str] | None = None,
        unavailable_reason: str | None = None,
        health_status: HealthStatus = HealthStatus.OK,
    ) -> None:
        self._id = provider_id
        self._models = tuple(models)
        self._scripted: deque[str] = deque(scripted or [])
        self._handler = handler
        self._fail_times = fail_times
        self._fail_with = fail_with
        self._delay = delay_seconds
        self._stream_chunks = tuple(stream_chunks or ())
        self._unavailable_reason = unavailable_reason
        self._health_status = health_status
        self._calls: list[ChatRequest] = []
        self._closed = False
        self._latencies: deque[float] = deque(maxlen=50)
        self._metadata = ProviderMetadata(
            id=provider_id,
            name=f"Mock Provider ({provider_id})",
            adapter_version="1.0.0",
            protocol="mock-v1",
            models=self._models,
            capabilities=tuple(
                {c for m in self._models for c in m.capabilities}
            ),
            verification="verified-docs",
            verification_sources=("in-repo tests",),
            verification_date="2026-12-18",
            notes="scriptable offline provider for tests/development",
        )

    # -- introspection ---------------------------------------------------
    @property
    def metadata(self) -> ProviderMetadata:
        return self._metadata

    @property
    def calls(self) -> tuple[ChatRequest, ...]:
        """Every request received (test observability)."""
        return tuple(self._calls)

    def available(self) -> tuple[bool, str]:
        if self._closed:
            return False, "provider closed"
        if self._unavailable_reason:
            return False, self._unavailable_reason
        return True, "ok"

    def check_health(self) -> ProviderHealth:
        ok, reason = self.available()
        return ProviderHealth(
            status=(
                self._health_status
                if ok
                else HealthStatus.FAILED
            ),
            reason=reason,
            checked_at=time.time(),
            consecutive_failures=(
                self._fail_times if not ok else 0
            ),
        )

    # -- call plumbing ---------------------------------------------------
    def _maybe_fail(self) -> None:
        if self._fail_times > 0:
            self._fail_times -= 1
            if self._fail_with is not None:
                raise self._fail_with
            raise ProviderError(
                f"{self._id}: scripted failure",
                context={"provider": self._id},
            )

    def _next_text(self, request: ChatRequest) -> str:
        if self._handler is not None:
            return self._handler(request)
        if self._scripted:
            if len(self._scripted) > 1:
                return self._scripted.popleft()
            return self._scripted[0]
        # Deterministic default: echo a stable digest of the prompt so
        # tests can assert real input→output propagation (not a canned
        # "success" string).
        digest = hashlib.sha256(request.prompt_text.encode()).hexdigest()[:16]
        if request.json_schema is not None:
            # Default mock honours a trivial schema contract: return a
            # minimal valid object the structured layer can validate
            # against ``{"type": "object"}``-style schemas; richer test
            # schemas use ``scripted``/``handler``.
            return json.dumps({"echo": digest, "ok": True})
        return f"mock[{digest}]"

    @staticmethod
    def _estimate_usage(request: ChatRequest, text: str) -> Usage:
        # Heuristic estimate, explicitly marked (never billing grade).
        in_tok = max(1, len(request.prompt_text) // 4)
        out_tok = max(1, len(text) // 4)
        return Usage(
            input_tokens=in_tok,
            output_tokens=out_tok,
            source=UsageSource.ESTIMATED,
        )

    def complete(self, request: ChatRequest) -> ProviderResponse:
        if self._closed:
            raise ProviderError(
                f"{self._id}: provider closed",
                context={"provider": self._id},
            )
        started = time.time()
        self._calls.append(request)
        if self._delay:
            time.sleep(self._delay)
        if request.cancel_token is not None and request.cancel_token.is_cancelled():
            from ..errors import RequestCancelledError

            raise RequestCancelledError(
                "request cancelled before provider call",
                context={"correlation_id": request.correlation_id},
            )
        self._maybe_fail()
        text = self._next_text(request)
        latency = (time.time() - started) * 1000.0
        self._latencies.append(latency)
        structured: dict[str, Any] | None = None
        if request.json_schema is not None:
            try:
                structured = json.loads(text)
            except json.JSONDecodeError:
                structured = None
        return ProviderResponse(
            text=text,
            provider_id=self._id,
            model=request.params.get("model", self._models[0].id)
            if self._models
            else "mock",
            usage=self._estimate_usage(request, text),
            latency_ms=latency,
            structured=structured,
            correlation_id=request.correlation_id,
        )

    def stream(self, request: ChatRequest) -> Iterator[StreamChunk]:
        if self._closed:
            raise ProviderError(
                f"{self._id}: provider closed",
                context={"provider": self._id},
            )
        self._calls.append(request)
        self._maybe_fail()
        chunks = self._stream_chunks
        if not chunks:
            text = self._next_text(request)
            # Yield in stable 16-char pieces for deterministic tests.
            chunks = tuple(
                text[i : i + 16] for i in range(0, len(text), 16)
            ) or ("",)
        for i, piece in enumerate(chunks):
            if request.cancel_token is not None and request.cancel_token.is_cancelled():
                from ..errors import RequestCancelledError

                raise RequestCancelledError(
                    "stream cancelled",
                    context={
                        "correlation_id": request.correlation_id,
                        "chunks_yielded": i,
                    },
                )
            yield StreamChunk(delta=piece, index=i)
        usage = self._estimate_usage(request, "".join(chunks))
        yield StreamChunk(
            delta="", index=len(chunks), finished=True, usage=usage
        )

    def close(self) -> None:
        self._closed = True


class SlowProvider(MockProvider):
    """Sleeps ``seconds`` per call — exercises timeout handling."""

    def __init__(self, seconds: float, provider_id: str = "slow", **kw: Any) -> None:
        super().__init__(provider_id, delay_seconds=seconds, **kw)


def scripted_failure(exc: Exception, times: int = 1) -> MockProvider:
    """Helper: a provider that fails the next ``times`` calls with ``exc``."""
    return MockProvider(fail_times=times, fail_with=exc)


__all__ = [
    "DEFAULT_MODELS",
    "MockProvider",
    "SlowProvider",
    "scripted_failure",
    "ProviderTimeoutError",
]
