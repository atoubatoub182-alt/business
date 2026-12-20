"""Group 6: rate limiting — throttling, quotas, concurrency,
Retry-After, emergency stop, backoff."""

from __future__ import annotations

import threading
import time

import pytest

from omar_acquire.errors import (
    EmergencyStopError,
    ProviderQuotaExceededError,
    ProviderRateLimitError,
)
from omar_acquire.ratelimit import RateLimiter, backoff_delay
from omar_acquire.types import RateLimitSpec


def _spec(**over) -> RateLimitSpec:
    base = dict(requests=3, per_seconds=1.0, daily_limit=100,
                concurrency=2, documented=True, note="test")
    base.update(over)
    return RateLimitSpec(**base)


class TestBurstThrottle:
    def test_burst_then_throttle_nonblocking(self):
        t = [100.0]
        rl = RateLimiter(clock=lambda: t[0])
        rl.configure("p", _spec(requests=2, per_seconds=10.0))
        # 2 immediate takes allowed (bucket capacity 2)
        rl.acquire("p", block=False)
        rl.acquire("p", block=False)
        with pytest.raises(ProviderRateLimitError):
            rl.acquire("p", block=False)

    def test_bucket_refills_over_time(self):
        t = [100.0]
        rl = RateLimiter(clock=lambda: t[0])
        rl.configure("p", _spec(requests=1, per_seconds=1.0))
        rl.acquire("p", block=False)
        with pytest.raises(ProviderRateLimitError):
            rl.acquire("p", block=False)
        t[0] += 1.1  # refill
        rl.acquire("p", block=False)

    def test_retry_after_block_honored(self):
        t = [100.0]
        rl = RateLimiter(clock=lambda: t[0])
        rl.configure("p", _spec())
        rl.penalize("p", 30.0)
        with pytest.raises(ProviderRateLimitError) as ei:
            rl.acquire("p", block=False)
        assert ei.value.retry_after >= 25.0

    def test_blocking_wait_until_block_expires(self):
        # the fake clock's origin must match the real monotonic origin:
        # `deadline` is a real monotonic timestamp, so a fixed origin
        # (e.g. 100.0) breaks on freshly-booted hosts where monotonic
        # uptime is still below it
        t = [time.monotonic()]
        rl = RateLimiter(clock=lambda: t[0])
        rl.configure("p", _spec())
        rl.penalize("p", 0.05)
        start = time.monotonic()
        # blocking acquire sleeps in small slices until eligible
        rl.acquire("p", deadline=time.monotonic() + 2.0)
        assert time.monotonic() - start < 2.0

    def test_deadline_exceeded_raises(self):
        rl = RateLimiter(clock=lambda: 1_000.0)
        rl.configure("p", _spec(requests=1, per_seconds=0.0001))
        rl.acquire("p", block=False)
        with pytest.raises(ProviderRateLimitError):
            rl.acquire("p", deadline=1_000.5, block=False)


class TestQuotas:
    def test_daily_quota_exceeded(self):
        rl = RateLimiter(clock=lambda: 100.0)
        rl.configure("p", _spec(daily_limit=2))
        rl.acquire("p", block=False)
        rl.acquire("p", block=False)
        with pytest.raises((ProviderQuotaExceededError,
                            ProviderRateLimitError)):
            rl.acquire("p", block=False)

    def test_global_quota(self):
        rl = RateLimiter(
            clock=lambda: 100.0,
            global_spec=_spec(requests=10, daily_limit=3,
                              concurrency=8),
        )
        rl.configure("a", _spec(daily_limit=100))
        rl.configure("b", _spec(daily_limit=100))
        rl.acquire("a", block=False)
        rl.acquire("a", block=False)
        rl.acquire("b", block=False)
        with pytest.raises((ProviderQuotaExceededError,
                            ProviderRateLimitError)):
            rl.acquire("b", block=False)

    def test_stats_recorded(self):
        rl = RateLimiter(clock=lambda: 100.0)
        rl.configure("p", _spec())
        rl.acquire("p", block=False)
        snap = rl.snapshot()
        assert snap["providers"]["p"]["acquired"] == 1


class TestConcurrency:
    def test_slot_limits_inflight(self):
        rl = RateLimiter(clock=lambda: 100.0)
        rl.configure("p", _spec(concurrency=1))
        entered = []
        errors = []

        def worker():
            try:
                with rl.slot("p"):
                    entered.append(1)
                    time.sleep(0.05)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(3)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        assert not errors
        assert len(entered) == 3  # all ran, never in parallel >1

    def test_null_slot_for_unknown_provider(self):
        rl = RateLimiter()
        with rl.slot("never-configured"):
            pass  # no semaphore -> pass-through, never blocks forever


class TestEmergencyStop:
    def test_stop_blocks_acquire(self):
        rl = RateLimiter(clock=lambda: 100.0)
        rl.configure("p", _spec())
        rl.emergency_stop("test")
        assert rl.stopped
        with pytest.raises(EmergencyStopError):
            rl.acquire("p", block=False)

    def test_resume_restores(self):
        rl = RateLimiter(clock=lambda: 100.0)
        rl.configure("p", _spec())
        rl.emergency_stop("test")
        rl.resume()
        rl.acquire("p", block=False)  # no raise
        assert not rl.stopped


class TestBackoff:
    def test_exponential_growth(self):
        assert backoff_delay(0, base=1.0) == 1.0
        assert backoff_delay(1, base=1.0) == 2.0
        assert backoff_delay(2, base=1.0) == 4.0

    def test_cap(self):
        assert backoff_delay(10, base=1.0, max_delay=8.0) == 8.0
