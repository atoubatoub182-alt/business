"""Failure classification, retry scheduling and dead-lettering.

Never retries blindly: each failure is classified into a
:class:`FailureCategory`; permanent categories (validation,
configuration, permanent application errors) skip retry entirely.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Mapping

from .errors import (
    BackgroundConfigError,
    CancellationError,
    TaskTimeoutError,
    TaskValidationError,
)
from .types import (
    FailureCategory,
    RETRYABLE_CATEGORIES,
    RetryPolicy,
    SideEffect,
    TaskStatus,
)

# Exception-class → category (order matters: first match wins)
_CLASS_RULES: tuple[tuple[type, FailureCategory], ...] = (
    (TaskValidationError, FailureCategory.VALIDATION),
    (BackgroundConfigError, FailureCategory.CONFIGURATION),
    (TaskTimeoutError, FailureCategory.TIMEOUT),
    (CancellationError, FailureCategory.CANCELLATION),
)


def classify_failure(exc: BaseException, *,
                     rate_limit_categories: frozenset[str] | None = None
                     ) -> FailureCategory:
    """Map an exception to a meaningful failure category."""
    for cls, cat in _CLASS_RULES:
        if isinstance(exc, cls):
            return cat
    # low-level connectivity/timeouts are transient
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return FailureCategory.TRANSIENT
    if "locked" in str(exc).lower() or \
            "database is locked" in str(exc).lower():
        return FailureCategory.TRANSIENT
    # provider/rate-limit conventions from omar_acquire / omar_ai
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "ratelimit" in name or "rate_limit" in name or \
            "429" in msg or "rate limited" in msg:
        return FailureCategory.RATE_LIMITED
    if "providerunavailable" in name or "unavailable" in msg or \
            "connection" in name:
        return FailureCategory.PROVIDER_UNAVAILABLE
    if isinstance(exc, (ImportError, AttributeError, NameError,
                        TypeError, ValueError, KeyError, IndexError,
                        NotImplementedError)):
        # programming errors in the handler → permanent, no retry
        return FailureCategory.PERMANENT
    if isinstance(exc, OSError):
        return FailureCategory.TRANSIENT
    if rate_limit_categories and str(exc) in rate_limit_categories:
        return FailureCategory.RATE_LIMITED
    return FailureCategory.UNKNOWN


@dataclass(frozen=True)
class RetryDecision:
    """What to do with a failed attempt."""

    action: str                       # retry | fail | dead_letter | cancel
    delay_seconds: float = 0.0
    category: str = FailureCategory.UNKNOWN.value
    reason: str = ""

    @property
    def will_retry(self) -> bool:
        return self.action == "retry"


def decide_retry(*, attempt_no: int, max_attempts: int,
                 policy: RetryPolicy, category: FailureCategory | str,
                 retry_after_seconds: float | None = None,
                 side_effect: SideEffect = SideEffect.IDEMPOTENT,
                 cancelled: bool = False,
                 random_fn=None) -> RetryDecision:
    """Bounded, classified retry decision (no blind loops)."""
    cat = (category if isinstance(category, FailureCategory)
           else FailureCategory(str(category)))
    if cancelled or cat is FailureCategory.CANCELLATION:
        return RetryDecision(action="cancel", category=cat.value,
                             reason="cancellation")
    if cat in (FailureCategory.VALIDATION,
               FailureCategory.CONFIGURATION,
               FailureCategory.PERMANENT):
        return RetryDecision(
            action="fail", category=cat.value,
            reason=f"permanent category {cat.value} — not retried")
    if not policy.is_retryable(cat):
        return RetryDecision(
            action="fail", category=cat.value,
            reason=f"category {cat.value} not in retryable set")
    if attempt_no >= max_attempts:
        return RetryDecision(
            action="dead_letter", category=cat.value,
            reason=f"retry exhausted after {attempt_no} attempts")
    if retry_after_seconds is not None:
        delay = max(0.0, float(retry_after_seconds))
        return RetryDecision(action="retry", delay_seconds=delay,
                             category=cat.value,
                             reason="explicit retry-after")
    delay = policy.delay_for(attempt_no, random_fn=random_fn)
    return RetryDecision(action="retry", delay_seconds=delay,
                         category=cat.value,
                         reason=f"backoff attempt {attempt_no}")


def retry_after_of(exc: BaseException) -> float | None:
    """Extract an explicit retry-after hint (seconds) if present."""
    for attr in ("retry_after", "retry_after_seconds"):
        val = getattr(exc, attr, None)
        if isinstance(val, (int, float)) and val >= 0:
            return float(val)
    # common header-style attribute
    hdr = getattr(exc, "headers", None)
    if isinstance(hdr, Mapping):
        raw = hdr.get("Retry-After") or hdr.get("retry-after")
        if raw is not None:
            try:
                return max(0.0, float(raw))
            except (TypeError, ValueError):
                return None
    return None


def jittered_sleep_seconds(base: float, *, jitter: float = 0.2,
                           random_fn=None) -> float:
    rng = random_fn or random.random
    if jitter <= 0:
        return base
    spread = base * jitter
    return max(0.0, base - spread + rng() * 2 * spread)
