"""Provider-aware rate limiting, quotas and emergency stop.

* token bucket per provider (``RateLimitSpec.requests`` every
  ``per_seconds``, optional burst);
* rolling 24h daily quota;
* global request quota across all providers;
* bounded concurrency (semaphore per provider);
* Retry-After support from provider 429 responses;
* exponential backoff helper for retries;
* one emergency stop switch for the whole engine.

No unbounded loops: every acquire path takes a deadline.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

from .errors import (
    EmergencyStopError,
    ProviderQuotaExceededError,
    ProviderRateLimitError,
)
from .types import RateLimitSpec

Clock = Callable[[], float]


@dataclass
class _Bucket:
    tokens: float
    updated: float


class RateLimiter:
    """Thread-safe multi-provider limiter + quotas."""

    def __init__(
        self,
        *,
        clock: Clock = time.monotonic,
        global_spec: RateLimitSpec | None = None,
    ) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._specs: dict[str, RateLimitSpec] = {}
        self._buckets: dict[str, _Bucket] = {}
        self._day_stamps: dict[str, deque[float]] = {}
        self._global = global_spec or RateLimitSpec(
            requests=1000, per_seconds=1.0, daily_limit=10_000,
            concurrency=8, documented=False, note="engine global default",
        )
        self._global_bucket = _Bucket(float(self._global.requests), clock())
        self._global_day: deque[float] = deque()
        self._inflight: dict[str, int] = {}
        self._semaphores: dict[str, threading.Semaphore] = {}
        self._stopped = False
        self._blocked_until: dict[str, float] = {}
        self.stats: dict[str, dict[str, int]] = {}

    # -- configuration -----------------------------------------------------
    def configure(self, provider_id: str, spec: RateLimitSpec) -> None:
        with self._lock:
            self._specs[provider_id] = spec
            self._buckets[provider_id] = _Bucket(
                float(spec.requests), self._clock()
            )
            self._semaphores[provider_id] = threading.Semaphore(
                max(1, spec.concurrency)
            )
            self._day_stamps.setdefault(provider_id, deque())
            self._inflight.setdefault(provider_id, 0)
            self.stats.setdefault(
                provider_id,
                {"acquired": 0, "throttled": 0, "quota_hits": 0},
            )

    def spec(self, provider_id: str) -> RateLimitSpec:
        with self._lock:
            return self._specs.get(provider_id, self._global)

    # -- emergency stop ----------------------------------------------------
    @property
    def stopped(self) -> bool:
        with self._lock:
            return self._stopped

    def emergency_stop(self, reason: str = "operator") -> None:
        with self._lock:
            self._stopped = True
            self._stop_reason = reason

    def resume(self) -> None:
        with self._lock:
            self._stopped = False
            self._stop_reason = ""

    def _check_stop(self) -> None:
        with self._lock:
            if self._stopped:
                raise EmergencyStopError(
                    "acquisition emergency stop is active",
                    context={"reason": getattr(self, "_stop_reason", "")},
                )

    # -- acquire -----------------------------------------------------------
    def acquire(
        self,
        provider_id: str,
        *,
        deadline: float | None = None,
        block: bool = True,
    ) -> None:
        """Take one request slot or raise (quota/throttle/stop).

        ``deadline`` is a monotonic timestamp; when exceeded,
        ``ProviderRateLimitError`` is raised — callers never spin
        unbounded.
        """
        self._check_stop()
        spec = self.spec(provider_id)
        now = self._clock()

        # provider-wide temporary block (Retry-After)
        with self._lock:
            blocked_until = self._blocked_until.get(provider_id, 0.0)
        if blocked_until > now:
            if not block or (deadline is not None and blocked_until > deadline):
                raise ProviderRateLimitError(
                    "provider cooling down after rate limit",
                    status=429,
                    retry_after=blocked_until - now,
                    context={"provider_id": provider_id},
                )
            now = self._clock()
            if blocked_until > now:
                time.sleep(min(blocked_until - now, 1.0))

        self._take_bucket(provider_id, spec, deadline=deadline, block=block)
        self._take_daily(provider_id, spec)
        self._take_global(deadline=deadline, block=block)
        with self._lock:
            self.stats.setdefault(
                provider_id, {"acquired": 0, "throttled": 0, "quota_hits": 0}
            )["acquired"] += 1

    def _take_bucket(
        self, provider_id: str, spec: RateLimitSpec,
        *, deadline: float | None, block: bool,
    ) -> None:
        while True:
            with self._lock:
                now = self._clock()
                bucket = self._buckets.setdefault(
                    provider_id, _Bucket(float(spec.requests), now)
                )
                elapsed = max(0.0, now - bucket.updated)
                bucket.tokens = min(
                    float(spec.requests),
                    bucket.tokens + elapsed * (spec.requests / max(spec.per_seconds, 1e-6)),
                )
                bucket.updated = now
                if bucket.tokens >= 1.0:
                    bucket.tokens -= 1.0
                    return
                need = (1.0 - bucket.tokens) * (
                    spec.per_seconds / max(spec.requests, 1)
                )
            if not block:
                with self._lock:
                    self.stats.setdefault(
                        provider_id,
                        {"acquired": 0, "throttled": 0, "quota_hits": 0},
                    )["throttled"] += 1
                raise ProviderRateLimitError(
                    "rate limit reached (non-blocking call)",
                    status=429,
                    retry_after=need,
                    context={"provider_id": provider_id},
                )
            if deadline is not None and self._clock() + need > deadline:
                with self._lock:
                    self.stats.setdefault(
                        provider_id,
                        {"acquired": 0, "throttled": 0, "quota_hits": 0},
                    )["throttled"] += 1
                raise ProviderRateLimitError(
                    "rate limit: no slot before deadline",
                    status=429,
                    retry_after=need,
                    context={"provider_id": provider_id},
                )
            time.sleep(min(max(need, 0.005), 0.25))

    def _take_daily(self, provider_id: str, spec: RateLimitSpec) -> None:
        with self._lock:
            now = self._clock()
            day = self._day_stamps.setdefault(provider_id, deque())
            cutoff = now - 86_400.0
            while day and day[0] < cutoff:
                day.popleft()
            if len(day) >= spec.daily_limit:
                self.stats.setdefault(
                    provider_id, {"acquired": 0, "throttled": 0, "quota_hits": 0}
                )["quota_hits"] += 1
                raise ProviderQuotaExceededError(
                    "provider daily request quota exhausted",
                    context={
                        "provider_id": provider_id,
                        "daily_limit": spec.daily_limit,
                    },
                )
            day.append(now)

    def _take_global(self, *, deadline: float | None, block: bool) -> None:
        while True:
            with self._lock:
                now = self._clock()
                elapsed = max(0.0, now - self._global_bucket.updated)
                self._global_bucket.tokens = min(
                    float(self._global.requests),
                    self._global_bucket.tokens
                    + elapsed * (self._global.requests / max(self._global.per_seconds, 1e-6)),
                )
                self._global_bucket.updated = now
                cutoff = now - 86_400.0
                while self._global_day and self._global_day[0] < cutoff:
                    self._global_day.popleft()
                if len(self._global_day) >= self._global.daily_limit:
                    raise ProviderQuotaExceededError(
                        "global daily request quota exhausted",
                        context={"daily_limit": self._global.daily_limit},
                    )
                if self._global_bucket.tokens >= 1.0:
                    self._global_bucket.tokens -= 1.0
                    self._global_day.append(now)
                    return
                need = (1.0 - self._global_bucket.tokens) * (
                    self._global.per_seconds / max(self._global.requests, 1)
                )
            if not block:
                raise ProviderRateLimitError(
                    "global rate limit reached", status=429,
                    retry_after=need,
                )
            if deadline is not None and self._clock() + need > deadline:
                raise ProviderRateLimitError(
                    "global rate limit: no slot before deadline",
                    status=429, retry_after=need,
                )
            time.sleep(min(max(need, 0.005), 0.25))

    # -- provider cooldown (Retry-After) -----------------------------------
    def penalize(self, provider_id: str, seconds: float) -> None:
        with self._lock:
            self._blocked_until[provider_id] = max(
                self._blocked_until.get(provider_id, 0.0),
                self._clock() + max(0.0, seconds),
            )

    # -- concurrency slot --------------------------------------------------
    def slot(self, provider_id: str):
        sem = self._semaphores.get(provider_id)
        if sem is None:
            return _NullSlot()
        return _Slot(sem)

    # -- introspection -----------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            return {
                "stopped": self._stopped,
                "providers": {
                    pid: {
                        "daily_used": len(
                            [
                                t
                                for t in self._day_stamps.get(pid, ())
                                if t > now - 86_400.0
                            ]
                        ),
                        "daily_limit": spec.daily_limit,
                        "cooldown_remaining": max(
                            0.0, self._blocked_until.get(pid, 0.0) - now
                        ),
                        **self.stats.get(pid, {}),
                    }
                    for pid, spec in self._specs.items()
                },
                "global_daily_used": len(
                    [t for t in self._global_day if t > now - 86_400.0]
                ),
                "global_daily_limit": self._global.daily_limit,
            }


class _NullSlot:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: Any) -> bool:
        return False


@dataclass
class _Slot:
    sem: threading.Semaphore

    def __enter__(self) -> None:
        self.sem.acquire()

    def __exit__(self, *exc: Any) -> bool:
        self.sem.release()
        return False


def backoff_delay(
    attempt: int,
    *,
    base: float = 0.5,
    factor: float = 2.0,
    max_delay: float = 30.0,
    jitter: float = 0.0,
) -> float:
    """Exponential backoff for retry loops (attempt starts at 0)."""
    delay = min(base * (factor ** attempt), max_delay)
    if jitter:
        delay += (jitter * delay)
    return delay


__all__ = ["RateLimiter", "backoff_delay"]
