"""Token estimation and usage tracking.

Estimates are clearly marked ``UsageSource.ESTIMATED`` and are **never**
presented as billing-grade numbers. When a provider reports usage, it
is recorded as ``ACTUAL`` and takes precedence in all accounting.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field
from typing import Any, Mapping

from .types import Usage, UsageSource


def estimate_tokens(text: str) -> int:
    """Heuristic token estimate (≈4 chars/token, floor 1).

    Good enough for budgeting and prompt-size management; never used
    for billing claims (provider-reported usage supersedes it).
    """
    if not text:
        return 0
    by_chars = math.ceil(len(text) / 4)
    by_words = max(1, len(text.split()))
    # Blend so short word-heavy text isn't overestimated.
    return max(1, int(round(by_chars * 0.7 + by_words * 0.3)))


def estimate_messages(messages: Any) -> int:
    """Estimate tokens across a sequence of Message-like objects."""
    total = 0
    for m in messages:
        content = getattr(m, "content", None)
        if content is None and isinstance(m, Mapping):
            content = m.get("content", "")
        total += estimate_tokens(str(content or ""))
        total += 4  # per-message framing overhead
    return total


@dataclass
class UsageRecord:
    correlation_id: str
    provider: str
    model: str
    task_type: str
    namespace: str
    usage: Usage
    cost_usd: float | None
    latency_ms: float
    cached: bool
    timestamp: float
    prompt_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "provider": self.provider,
            "model": self.model,
            "task_type": self.task_type,
            "namespace": self.namespace,
            "input_tokens": self.usage.input_tokens,
            "output_tokens": self.usage.output_tokens,
            "cached_input_tokens": self.usage.cached_input_tokens,
            "usage_source": self.usage.source.value,
            "cost_usd": self.cost_usd,
            "latency_ms": round(self.latency_ms, 3),
            "cached": self.cached,
            "timestamp": self.timestamp,
            "prompt_id": self.prompt_id,
        }


@dataclass
class ModelUsageStats:
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: float = 0.0
    unpriced_requests: int = 0
    actual_usage_requests: int = 0
    total_latency_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "unpriced_requests": self.unpriced_requests,
            "actual_usage_requests": self.actual_usage_requests,
            "avg_latency_ms": (
                round(self.total_latency_ms / self.requests, 3)
                if self.requests
                else 0.0
            ),
        }


class UsageTracker:
    """Thread-safe per-model / per-task usage accounting."""

    def __init__(self, *, max_records: int = 2000) -> None:
        self._lock = threading.RLock()
        self._records: list[UsageRecord] = []
        self._max_records = max_records
        self._by_model: dict[str, ModelUsageStats] = {}
        self._by_task: dict[str, ModelUsageStats] = {}
        self._totals = ModelUsageStats()
        self._actual_tokens = 0
        self._estimated_tokens = 0

    def record(self, rec: UsageRecord) -> None:
        with self._lock:
            self._records.append(rec)
            if len(self._records) > self._max_records:
                del self._records[: len(self._records) - self._max_records]
            for bucket, key in (
                (self._by_model, f"{rec.provider}/{rec.model}"),
                (self._by_task, rec.task_type),
            ):
                stats = bucket.setdefault(key, ModelUsageStats())
                self._accumulate(stats, rec)
            self._accumulate(self._totals, rec)
            if rec.usage.is_actual:
                self._actual_tokens += rec.usage.total_tokens
            else:
                self._estimated_tokens += rec.usage.total_tokens

    @staticmethod
    def _accumulate(stats: ModelUsageStats, rec: UsageRecord) -> None:
        stats.requests += 1
        stats.input_tokens += rec.usage.input_tokens
        stats.output_tokens += rec.usage.output_tokens
        stats.cached_input_tokens += rec.usage.cached_input_tokens
        if rec.cost_usd is not None:
            stats.cost_usd += rec.cost_usd
        else:
            stats.unpriced_requests += 1
        if rec.usage.is_actual:
            stats.actual_usage_requests += 1
        stats.total_latency_ms += rec.latency_ms

    # -- queries ---------------------------------------------------------
    def totals(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self._totals.as_dict(),
                "actual_usage_tokens": self._actual_tokens,
                "estimated_usage_tokens": self._estimated_tokens,
                "records": len(self._records),
            }

    def by_model(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: v.as_dict() for k, v in sorted(self._by_model.items())}

    def by_task(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: v.as_dict() for k, v in sorted(self._by_task.items())}

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return [r.as_dict() for r in self._records[-limit:]]

    def clear(self) -> None:
        with self._lock:
            self._records.clear()
            self._by_model.clear()
            self._by_task.clear()
            self._totals = ModelUsageStats()
            self._actual_tokens = 0
            self._estimated_tokens = 0


__all__ = [
    "estimate_messages",
    "estimate_tokens",
    "ModelUsageStats",
    "UsageRecord",
    "UsageTracker",
    "UsageSource",
]
