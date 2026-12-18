"""AI Observability: request logs, latency/token/cost/cache metrics,
routing decisions, correlation ids — with secret & content redaction.

Content policy: full prompt/response text is **never** stored by
default. Logs keep metadata + a content hash + sizes. Enabling
``log_content`` stores truncated, redacted snippets only.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .redaction import redact
from .types import Usage

DEFAULT_LOG_CONTENT_CHARS = 200


@dataclass
class RequestLog:
    correlation_id: str
    timestamp: float
    provider: str
    model: str
    task_type: str
    namespace: str
    latency_ms: float
    usage: Usage
    cost_usd: float | None
    cached: bool
    status: str                     # ok | error | cancelled | degraded
    error_code: str = ""
    route_reason: str = ""
    used_fallback: bool = False
    degraded: bool = False
    prompt_id: str = ""
    prompt_version: str = ""
    input_tokens_est: int = 0
    output_tokens: int = 0
    content_hash: str = ""
    prompt_chars: int = 0
    response_chars: int = 0
    prompt_snippet: str = ""        # only when log_content enabled
    response_snippet: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "timestamp": self.timestamp,
            "provider": self.provider,
            "model": self.model,
            "task_type": self.task_type,
            "namespace": self.namespace,
            "latency_ms": round(self.latency_ms, 3),
            "input_tokens": self.usage.input_tokens,
            "output_tokens": self.usage.output_tokens,
            "usage_source": self.usage.source.value,
            "cost_usd": self.cost_usd,
            "cached": self.cached,
            "status": self.status,
            "error_code": self.error_code,
            "route_reason": self.route_reason,
            "used_fallback": self.used_fallback,
            "degraded": self.degraded,
            "prompt_id": self.prompt_id,
            "prompt_version": self.prompt_version,
            "content_hash": self.content_hash,
            "prompt_chars": self.prompt_chars,
            "response_chars": self.response_chars,
            **(
                {"prompt_snippet": self.prompt_snippet,
                 "response_snippet": self.response_snippet}
                if self.prompt_snippet or self.response_snippet
                else {}
            ),
        }


class AIMonitor:
    """Bounded, thread-safe metrics + logs for the AI subsystem."""

    def __init__(
        self,
        *,
        max_logs: int = 1_000,
        log_content: bool = False,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.log_content = log_content
        self._emit = emit
        self._clock = clock
        self._lock = threading.RLock()
        self._logs: deque[RequestLog] = deque(maxlen=max_logs)
        self._latencies: deque[float] = deque(maxlen=500)
        self._counters: dict[str, int] = {}
        self._by_model: dict[str, dict[str, float]] = {}
        self._routing_decisions: deque[dict[str, Any]] = deque(maxlen=200)
        self._provider_status: dict[str, dict[str, Any]] = {}

    # -- recording -------------------------------------------------------
    def _bump(self, key: str, n: int = 1) -> None:
        self._counters[key] = self._counters.get(key, 0) + n

    def record_request(self, log: RequestLog) -> None:
        with self._lock:
            self._logs.append(log)
            self._latencies.append(log.latency_ms)
            self._bump("requests_total")
            self._bump(f"status.{log.status}")
            if log.cached:
                self._bump("cache_hits")
            if log.used_fallback:
                self._bump("fallbacks")
            if log.degraded:
                self._bump("degraded_routes")
            if log.error_code:
                self._bump(f"error.{log.error_code}")
            bucket = self._by_model.setdefault(
                f"{log.provider}/{log.model}",
                {
                    "requests": 0, "latency_total": 0.0,
                    "input_tokens": 0, "output_tokens": 0,
                    "cost_usd": 0.0, "errors": 0, "cache_hits": 0,
                },
            )
            bucket["requests"] += 1
            bucket["latency_total"] += log.latency_ms
            bucket["input_tokens"] += log.usage.input_tokens
            bucket["output_tokens"] += log.usage.output_tokens
            if log.cost_usd is not None:
                bucket["cost_usd"] += log.cost_usd
            if log.status == "error":
                bucket["errors"] += 1
            if log.cached:
                bucket["cache_hits"] += 1

    def record_route(self, decision: Mapping[str, Any],
                     correlation_id: str) -> None:
        entry = {
            "correlation_id": correlation_id,
            "timestamp": self._clock(),
            **dict(decision),
        }
        with self._lock:
            self._routing_decisions.append(entry)
        if self._emit:
            self._emit("ai.route.decided", entry)

    def record_provider_status(
        self, provider: str, status: Mapping[str, Any]
    ) -> None:
        with self._lock:
            self._provider_status[provider] = {
                **dict(status), "updated_at": self._clock()
            }

    def mark_cache_hit(self) -> None:
        with self._lock:
            self._bump("cache_hits")

    def mark_cache_miss(self) -> None:
        with self._lock:
            self._bump("cache_misses")

    # -- queries ---------------------------------------------------------
    @staticmethod
    def content_hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _snippet(text: str) -> str:
        from .redaction import redact as _redact

        clipped = text[:DEFAULT_LOG_CONTENT_CHARS]
        # Redact secret-looking spans inside the content too.
        safe = _redact({"_t": clipped})["_t"]
        return str(safe)

    def build_log(
        self,
        *,
        correlation_id: str,
        provider: str,
        model: str,
        task_type: str,
        namespace: str,
        latency_ms: float,
        usage: Usage,
        cost_usd: float | None,
        cached: bool,
        status: str,
        prompt_text: str = "",
        response_text: str = "",
        error_code: str = "",
        route_reason: str = "",
        used_fallback: bool = False,
        degraded: bool = False,
        prompt_id: str = "",
        prompt_version: str = "",
    ) -> RequestLog:
        return RequestLog(
            correlation_id=correlation_id,
            timestamp=self._clock(),
            provider=provider,
            model=model,
            task_type=task_type,
            namespace=namespace,
            latency_ms=latency_ms,
            usage=usage,
            cost_usd=cost_usd,
            cached=cached,
            status=status,
            error_code=error_code,
            route_reason=route_reason,
            used_fallback=used_fallback,
            degraded=degraded,
            prompt_id=prompt_id,
            prompt_version=prompt_version,
            input_tokens_est=usage.input_tokens,
            output_tokens=usage.output_tokens,
            content_hash=self.content_hash(
                prompt_text + "\x00" + response_text
            ) if (prompt_text or response_text) else "",
            prompt_chars=len(prompt_text),
            response_chars=len(response_text),
            prompt_snippet=(
                self._snippet(prompt_text)
                if self.log_content and prompt_text
                else ""
            ),
            response_snippet=(
                self._snippet(response_text)
                if self.log_content and response_text
                else ""
            ),
        )

    # -- aggregation -----------------------------------------------------
    @staticmethod
    def _percentile(samples: list[float], p: float) -> float:
        if not samples:
            return 0.0
        ordered = sorted(samples)
        idx = min(len(ordered) - 1, int(round(p * (len(ordered) - 1))))
        return ordered[idx]

    def snapshot(self) -> dict[str, Any]:
        """Redacted metrics snapshot (safe for diagnostics/logging)."""
        with self._lock:
            lat = list(self._latencies)
            by_model = {
                k: {
                    **{kk: (round(vv, 6) if isinstance(vv, float) else vv)
                       for kk, vv in v.items()},
                    "avg_latency_ms": (
                        round(v["latency_total"] / v["requests"], 3)
                        if v["requests"]
                        else 0.0
                    ),
                }
                for k, v in sorted(self._by_model.items())
            }
            # remove the raw total after computing avg
            for v in by_model.values():
                v.pop("latency_total", None)
            statuses = {
                k.split(".", 1)[1]: v
                for k, v in self._counters.items()
                if k.startswith("status.")
            }
            total_req = self._counters.get("requests_total", 0)
            errors = statuses.get("error", 0)
            hits = self._counters.get("cache_hits", 0)
            misses = self._counters.get("cache_misses", 0)
            return {
                "requests_total": total_req,
                "statuses": statuses,
                "error_rate": round(errors / total_req, 4) if total_req else 0.0,
                "latency_ms": {
                    "p50": round(self._percentile(lat, 0.50), 3),
                    "p95": round(self._percentile(lat, 0.95), 3),
                    "max": round(max(lat), 3) if lat else 0.0,
                    "samples": len(lat),
                },
                "cache": {
                    "hits": hits,
                    "misses": misses,
                    "hit_rate": (
                        round(hits / (hits + misses), 4)
                        if (hits + misses)
                        else 0.0
                    ),
                },
                "fallbacks": self._counters.get("fallbacks", 0),
                "degraded_routes": self._counters.get("degraded_routes", 0),
                "errors_by_code": {
                    k.split(".", 1)[1]: v
                    for k, v in sorted(self._counters.items())
                    if k.startswith("error.")
                },
                "by_model": by_model,
                "providers": redact(dict(self._provider_status)),
                "recent_routes": [
                    redact(dict(r)) for r in list(self._routing_decisions)[-20:]
                ],
                "logs_retained": len(self._logs),
                "log_content_enabled": self.log_content,
            }

    def recent_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [redact(log.as_dict()) for log in list(self._logs)[-limit:]]

    def logs_for(self, correlation_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return [
                redact(log.as_dict())
                for log in self._logs
                if log.correlation_id == correlation_id
            ]

    def reset(self) -> None:
        with self._lock:
            self._logs.clear()
            self._latencies.clear()
            self._counters.clear()
            self._by_model.clear()
            self._routing_decisions.clear()
            self._provider_status.clear()


def safe_event_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Redact any event payload before it hits the EventBus/log."""
    return redact(dict(payload))


__all__ = [
    "AIMonitor",
    "DEFAULT_LOG_CONTENT_CHARS",
    "RequestLog",
    "safe_event_payload",
]
