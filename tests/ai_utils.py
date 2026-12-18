"""Shared helpers for the Phase 1.2 AI test suite.

Everything here is offline: mock providers, fake transports, no
network. Test success never depends on internet access.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from omar_ai import AIIntelligenceModule, ChatRequest, TaskType, Complexity
from omar_core import CoreEngine

#: Default module config: one mock provider with all three tiers.
DEFAULT_MODULE_CFG: dict[str, Any] = {
    "providers": [
        {
            "id": "mock",
            "kind": "mock",
            "models": ["mock-economy", "mock-standard", "mock-premium"],
        }
    ],
    "model_tiers": {
        "mock-economy": "economy",
        "mock-standard": "standard",
        "mock-premium": "premium",
    },
    "retry": {
        "max_attempts": 3,
        "base_delay": 0.0,
        "max_delay": 0.0,
        "jitter": 0.0,
    },
}


def make_engine(
    module_cfg: Mapping[str, Any] | None = None,
    *,
    register: list[Any] | None = None,
    start: bool = True,
) -> CoreEngine:
    """Build an engine with the AI module (and optional extras)."""
    cfg = {
        "modules": {
            "ai.intelligence": dict(
                DEFAULT_MODULE_CFG if module_cfg is None else module_cfg
            )
        }
    }
    engine = CoreEngine(cfg)
    engine.register_module(AIIntelligenceModule())
    for extra in register or []:
        engine.register_module(extra)
    if start:
        engine.start()
    return engine


def inference(engine: CoreEngine) -> Any:
    return engine.get_service("ai.inference")


def general(text: str = "hello", **kw: Any) -> ChatRequest:
    kw.setdefault("task_type", TaskType.GENERAL)
    kw.setdefault("complexity", Complexity.MEDIUM)
    return ChatRequest.of(text, **kw)


# ---------------------------------------------------------------------------
# Fake HTTP transport for Astra tests (records calls; scripted responses)
# ---------------------------------------------------------------------------


class FakeResponse:
    def __init__(
        self,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
    ) -> None:
        self.status = status
        # Real http.client responses are lower-cased by UrllibTransport;
        # mimic that so header lookups behave identically.
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.body = body


class FakeTransport:
    """Scriptable transport implementing the HttpTransport interface."""

    def __init__(
        self,
        responses: list[FakeResponse] | None = None,
        *,
        sse_lines: list[bytes] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.responses = list(responses or [])
        self.sse_lines = list(sse_lines or [])
        self.error = error
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def _raise_contract_error(self) -> None:
        """Raise like UrllibTransport: typed errors only."""
        from omar_ai.errors import ProviderTimeoutError, TransportError

        assert self.error is not None
        if isinstance(self.error, (TimeoutError,)):
            raise ProviderTimeoutError(
                f"request timed out: {self.error}",
                context={"cause": type(self.error).__name__},
            ) from self.error
        if isinstance(self.error, (ConnectionError, OSError)):
            raise TransportError(
                f"connection failed: {self.error}",
                context={"cause": type(self.error).__name__},
            ) from self.error
        raise self.error

    def _next(self) -> FakeResponse:
        if self.error is not None:
            self._raise_contract_error()
        if not self.responses:
            raise AssertionError("FakeTransport: no scripted response left")
        return self.responses.pop(0)

    def post_json(self, url, headers, body, timeout):
        self.calls.append(
            {"method": "POST", "url": url, "headers": dict(headers),
             "body": dict(body), "timeout": timeout}
        )
        resp = self._next()
        return resp.status, resp.headers, resp.body

    def stream_post(self, url, headers, body, timeout):
        self.calls.append(
            {"method": "STREAM", "url": url, "headers": dict(headers),
             "body": dict(body), "timeout": timeout}
        )
        if self.error is not None:
            self._raise_contract_error()
        # Yield one SSE line at a time (like resp.readline()).
        for chunk in self.sse_lines:
            parts = chunk.split(b"\n")
            for i, part in enumerate(parts):
                if part or i < len(parts) - 1:
                    yield part + b"\n"

    def get(self, url, headers, timeout):
        self.calls.append(
            {"method": "GET", "url": url, "headers": dict(headers),
             "timeout": timeout}
        )
        resp = self._next()
        return resp.status, resp.headers, resp.body

    def close(self) -> None:
        self.closed = True


def json_body(obj: Any) -> bytes:
    import json

    return json.dumps(obj).encode("utf-8")


def sse_event(data: Mapping[str, Any]) -> bytes:
    import json

    return f"data: {json.dumps(dict(data))}\n\n".encode("utf-8")


def engine_with_events(
    module_cfg: Mapping[str, Any] | None = None,
) -> tuple[CoreEngine, list[tuple[str, dict]]]:
    """Engine plus a capture list of (topic, payload) events."""
    captured: list[tuple[str, dict]] = []
    cfg = {
        "modules": {
            "ai.intelligence": dict(
                DEFAULT_MODULE_CFG if module_cfg is None else module_cfg
            )
        }
    }
    engine = CoreEngine(cfg)
    engine.register_module(AIIntelligenceModule())
    for topic in (
        "ai.inference.started",
        "ai.inference.activated",
        "ai.inference.stopped",
        "ai.request.started",
        "ai.request.completed",
        "ai.request.failed",
        "ai.request.cancelled",
        "ai.request.deduplicated",
        "ai.request.retry",
        "ai.route.decided",
        "ai.route.fallback",
        "ai.budget.alert",
        "ai.budget.exhausted",
        "ai.cache.stored",
        "ai.prompt.rendered",
    ):
        engine.events.subscribe(
            topic,
            lambda ev, t=topic: captured.append((t, dict(ev.payload))),
        )
    engine.start()
    return engine, captured


__all__ = [
    "DEFAULT_MODULE_CFG",
    "FakeResponse",
    "FakeTransport",
    "engine_with_events",
    "general",
    "inference",
    "json_body",
    "make_engine",
    "sse_event",
]
