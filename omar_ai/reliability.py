"""AI Reliability Layer: timeout, retry, circuit breaker, dedup, cancel.

All time-dependent pieces accept injectable clocks/sleepers so tests
run deterministically and instantly — no real sleeps in the suite.
"""

from __future__ import annotations

import hashlib
import json
import random
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping, TypeVar

from .errors import (
    AIError,
    ProviderError,
    ProviderRateLimitError,
    ProviderServerError,
    ProviderTimeoutError,
    RequestCancelledError,
    TransportError,
)

T = TypeVar("T")

#: Errors that are safe to retry (transient / rate-limit / server).
RETRYABLE_ERRORS = (
    ProviderRateLimitError,
    ProviderServerError,
    ProviderTimeoutError,
    TransportError,
)

#: HTTP statuses considered transient (mirrors RETRYABLE_ERRORS).
RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})


class CircuitState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded exponential backoff with jitter."""

    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    jitter: float = 0.1           # ± fraction of the delay
    retry_on: tuple[type[BaseException], ...] = RETRYABLE_ERRORS

    def delay_for(self, attempt: int, *, retry_after: float | None = None) -> float:
        """attempt is 1-based (delay after attempt #1 failure)."""
        if retry_after is not None and retry_after >= 0:
            return min(float(retry_after), self.max_delay)
        raw = min(self.base_delay * (2 ** (attempt - 1)), self.max_delay)
        if self.jitter <= 0:
            return raw
        spread = raw * self.jitter
        return max(0.0, raw + random.uniform(-spread, spread))

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "RetryPolicy":
        return cls(
            max_attempts=int(cfg.get("max_attempts", 3)),
            base_delay=float(cfg.get("base_delay", 0.5)),
            max_delay=float(cfg.get("max_delay", 8.0)),
            jitter=float(cfg.get("jitter", 0.1)),
        )


class CancellationToken:
    """Thread-safe cooperative cancellation."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self, context: Mapping[str, Any] | None = None) -> None:
        if self._event.is_set():
            raise RequestCancelledError(
                "request cancelled", context=dict(context or {})
            )


class CircuitBreaker:
    """Per-provider circuit breaker (thread-safe, clock-injectable).

    CLOSED → (failures ≥ threshold) → OPEN → (recovery timeout) →
    HALF_OPEN → (single probe succeeds) → CLOSED / (probe fails) → OPEN.
    """

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        recovery_seconds: float = 30.0,
        half_open_max_calls: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.recovery_seconds = float(recovery_seconds)
        self.half_open_max_calls = max(1, int(half_open_max_calls))
        self._clock = clock
        self._lock = threading.RLock()
        self._state = CircuitState.CLOSED
        self._failures = 0
        self._opened_at = 0.0
        self._half_open_inflight = 0
        self._state_changes: list[tuple[str, float]] = []

    @property
    def state(self) -> CircuitState:
        with self._lock:
            self._maybe_transition_locked()
            return self._state

    @property
    def failures(self) -> int:
        with self._lock:
            return self._failures

    @property
    def history(self) -> tuple[tuple[str, float], ...]:
        with self._lock:
            return tuple(self._state_changes)

    def _maybe_transition_locked(self) -> None:
        if self._state is CircuitState.OPEN:
            if self._clock() - self._opened_at >= self.recovery_seconds:
                self._transition_locked(CircuitState.HALF_OPEN)

    def _transition_locked(self, target: CircuitState) -> None:
        if target is self._state:
            return
        self._state = target
        self._state_changes.append((target.value, self._clock()))
        if target is CircuitState.HALF_OPEN:
            self._half_open_inflight = 0

    def allow(self) -> bool:
        """Whether a call may proceed right now."""
        with self._lock:
            self._maybe_transition_locked()
            if self._state is CircuitState.CLOSED:
                return True
            if self._state is CircuitState.OPEN:
                return False
            # HALF_OPEN: limited probes.
            if self._half_open_inflight < self.half_open_max_calls:
                self._half_open_inflight += 1
                return True
            return False

    def on_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._transition_locked(CircuitState.CLOSED)

    def on_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._state is CircuitState.HALF_OPEN:
                self._transition_locked(CircuitState.OPEN)
                self._opened_at = self._clock()
                return
            if self._failures >= self.failure_threshold:
                self._transition_locked(CircuitState.OPEN)
                self._opened_at = self._clock()

    def reset(self) -> None:
        with self._lock:
            self._failures = 0
            self._transition_locked(CircuitState.CLOSED)


class SlidingWindowRateLimiter:
    """Client-side request-rate limiter (per provider, best effort)."""

    def __init__(
        self,
        max_requests: int,
        window_seconds: float = 60.0,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = float(window_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: list[float] = []

    def try_acquire(self) -> bool:
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            self._hits = [t for t in self._hits if t > cutoff]
            if len(self._hits) >= self.max_requests:
                return False
            self._hits.append(now)
            return True

    def wait_time(self) -> float:
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            active = [t for t in self._hits if t > cutoff]
            if len(active) < self.max_requests:
                return 0.0
            oldest = min(active)
            return max(0.0, oldest + self.window_seconds - now)


@dataclass
class _Inflight:
    future: Future = field(default_factory=Future)
    waiters: int = 1


class RequestDeduplicator:
    """In-flight request deduplication.

    Identical concurrent requests (same cache key) share one execution:
    the first caller performs the work, concurrent callers wait for the
    same result. Completed results are *not* retained (the response
    cache owns durability).
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.enabled = enabled
        self._clock = clock
        self._lock = threading.Lock()
        self._inflight: dict[str, _Inflight] = {}
        self.stats = {"joined": 0, "executed": 0, "expired": 0}

    @staticmethod
    def key_for(payload: Mapping[str, Any]) -> str:
        """Stable hash of a request payload (sorted keys)."""
        blob = json.dumps(payload, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def begin(self, key: str) -> tuple[bool, Future]:
        """Returns (is_owner, future). Owner must run+complete the work."""
        if not self.enabled:
            return True, Future()
        with self._lock:
            entry = self._inflight.get(key)
            if entry is None:
                self._inflight[key] = _Inflight()
                self.stats["executed"] += 1
                return True, self._inflight[key].future
            entry.waiters += 1
            self.stats["joined"] += 1
            return False, entry.future

    def finish(self, key: str, *, result: Any = None,
               error: BaseException | None = None) -> None:
        with self._lock:
            entry = self._inflight.pop(key, None)
        if entry is None:
            return
        if error is not None:
            entry.future.set_exception(error)
        else:
            entry.future.set_result(result)

    def abandon(self, key: str) -> None:
        """Drop an in-flight entry without completing it (safety)."""
        with self._lock:
            self._inflight.pop(key, None)

    @property
    def inflight_count(self) -> int:
        with self._lock:
            return len(self._inflight)


class Retrier:
    """Executes a callable with retry policy + breaker + rate limiting."""

    def __init__(
        self,
        *,
        policy: RetryPolicy | None = None,
        breaker: CircuitBreaker | None = None,
        limiter: SlidingWindowRateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        on_retry: Callable[[int, BaseException, float], None] | None = None,
    ) -> None:
        self.policy = policy or RetryPolicy()
        self.breaker = breaker
        self.limiter = limiter
        self._sleep = sleep
        self._on_retry = on_retry

    @staticmethod
    def _retry_after(exc: BaseException) -> float | None:
        if isinstance(exc, ProviderRateLimitError):
            value = exc.context.get("retry_after")
            try:
                return float(value) if value is not None else None
            except (TypeError, ValueError):
                return None
        return None

    def run(self, fn: Callable[[], T], *, context: Mapping[str, Any] | None = None) -> T:
        ctx = dict(context or {})
        if self.breaker is not None and not self.breaker.allow():
            raise ProviderError(
                "circuit breaker open — provider unavailable",
                code="CIRCUIT_OPEN",
                context={**ctx, "breaker": "OPEN"},
            )
        attempts = self.policy.max_attempts
        last_exc: BaseException | None = None
        for attempt in range(1, attempts + 1):
            if self.limiter is not None and not self.limiter.try_acquire():
                wait = self.limiter.wait_time()
                if attempt < attempts and wait <= self.policy.max_delay:
                    self._sleep(wait)
                    continue
                raise ProviderError(
                    "client-side rate limit exceeded",
                    code="RATE_LIMITED",
                    context={**ctx, "wait_seconds": round(wait, 3)},
                )
            try:
                result = fn()
            except RequestCancelledError:
                # Cancellation is not a provider failure: no breaker
                # bookkeeping, no retry.
                raise
            except self.policy.retry_on as exc:  # transient class
                last_exc = exc
                if attempt >= attempts:
                    break
                delay = self.policy.delay_for(
                    attempt, retry_after=self._retry_after(exc)
                )
                if self._on_retry is not None:
                    self._on_retry(attempt, exc, delay)
                if delay > 0:
                    self._sleep(delay)
                continue
            except Exception:
                # Non-retryable: propagate immediately (after breaker).
                if self.breaker is not None:
                    self.breaker.on_failure()
                raise
            else:
                if self.breaker is not None:
                    self.breaker.on_success()
                return result
        assert last_exc is not None
        if self.breaker is not None:
            self.breaker.on_failure()
        raise last_exc


def dedup_payload(
    *,
    provider: str,
    model: str,
    messages: list[Mapping[str, Any]],
    params: Mapping[str, Any],
    json_schema: Mapping[str, Any] | None,
    namespace: str,
) -> dict[str, Any]:
    """Build the dedup/cache identity for a request.

    Includes the isolation namespace so two users' identical prompts
    never share an in-flight call or cache entry.
    """
    return {
        "provider": provider,
        "model": model,
        "messages": list(messages),
        "params": dict(params),
        "schema": dict(json_schema) if json_schema else None,
        "namespace": namespace,
    }


__all__ = [
    "CancellationToken",
    "CircuitBreaker",
    "CircuitState",
    "RequestDeduplicator",
    "RETRYABLE_ERRORS",
    "RETRYABLE_STATUSES",
    "Retrier",
    "RetryPolicy",
    "SlidingWindowRateLimiter",
    "dedup_payload",
]
