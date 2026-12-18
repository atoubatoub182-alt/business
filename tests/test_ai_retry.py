"""Group 10 — retry, backoff, timeout, rate limiting, cancellation."""

from __future__ import annotations

import pytest

from omar_ai import CancellationToken, ChatRequest, RetryPolicy
from omar_ai.errors import (
    ProviderRateLimitError,
    ProviderServerError,
    ProviderTimeoutError,
    RequestCancelledError,
    TransportError,
)
from omar_ai.reliability import (
    RETRYABLE_ERRORS,
    SlidingWindowRateLimiter,
    Retrier,
)


class TestRetryPolicy:
    def test_default_policy_is_bounded(self):
        p = RetryPolicy()
        assert p.max_attempts == 3
        assert p.max_delay == 8.0
        assert 0 < p.jitter <= 1

    def test_exponential_backoff(self):
        p = RetryPolicy(base_delay=1.0, max_delay=100.0, jitter=0.0)
        assert p.delay_for(1) == pytest.approx(1.0)
        assert p.delay_for(2) == pytest.approx(2.0)
        assert p.delay_for(3) == pytest.approx(4.0)

    def test_backoff_is_capped(self):
        p = RetryPolicy(base_delay=1.0, max_delay=5.0, jitter=0.0)
        assert p.delay_for(10) == 5.0

    def test_jitter_stays_in_bounds(self):
        p = RetryPolicy(base_delay=2.0, max_delay=100.0, jitter=0.1)
        for _ in range(50):
            d = p.delay_for(1)
            assert 1.8 <= d <= 2.2

    def test_retry_after_header_wins(self):
        p = RetryPolicy(base_delay=0.1, max_delay=8.0, jitter=0.0)
        assert p.delay_for(1, retry_after=3.0) == 3.0
        # capped by max_delay
        assert p.delay_for(1, retry_after=99.0) == 8.0

    def test_retryable_error_classes(self):
        assert ProviderRateLimitError in RETRYABLE_ERRORS
        assert ProviderServerError in RETRYABLE_ERRORS
        assert ProviderTimeoutError in RETRYABLE_ERRORS
        assert TransportError in RETRYABLE_ERRORS


class TestRetrier:
    def make(self, policy=None, **kw) -> tuple[Retrier, list]:
        sleeps: list[float] = []
        kw.setdefault("sleep", sleeps.append)
        return Retrier(policy=policy or RetryPolicy(max_attempts=3,
                                                    base_delay=0.5,
                                                    jitter=0.0), **kw), sleeps

    def test_success_first_try_no_sleep(self):
        retrier, sleeps = self.make()
        assert retrier.run(lambda: "ok") == "ok"
        assert sleeps == []

    def test_retries_transient_then_succeeds(self):
        retrier, sleeps = self.make()
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            if calls["n"] < 3:
                raise ProviderServerError("transient", context={})
            return "recovered"

        assert retrier.run(flaky) == "recovered"
        assert calls["n"] == 3
        assert len(sleeps) == 2
        assert sleeps[0] == pytest.approx(0.5)
        assert sleeps[1] == pytest.approx(1.0)

    def test_exhausted_raises_last_error(self):
        retrier, _ = self.make()

        def always_fails():
            raise ProviderServerError("still broken", context={})

        with pytest.raises(ProviderServerError):
            retrier.run(always_fails)

    def test_non_retryable_fails_immediately(self):
        retrier, sleeps = self.make()
        calls = {"n": 0}

        def fails():
            calls["n"] += 1
            raise ValueError("bug, not transient")

        with pytest.raises(ValueError):
            retrier.run(fails)
        assert calls["n"] == 1
        assert sleeps == []

    def test_retry_callback_invoked(self):
        seen = []
        retrier, _ = self.make(
            on_retry=lambda attempt, exc, delay: seen.append(
                (attempt, type(exc).__name__, delay)
            )
        )

        def flaky():
            if len(seen) == 0:
                raise ProviderTimeoutError("t", context={})
            return "done"

        assert retrier.run(flaky) == "done"
        assert seen and seen[0][0] == 1
        assert seen[0][1] == "ProviderTimeoutError"

    def test_rate_limit_error_retries_with_retry_after(self):
        sleeps: list[float] = []
        retrier = Retrier(
            policy=RetryPolicy(max_attempts=2, base_delay=0.01,
                               max_delay=10.0, jitter=0.0),
            sleep=sleeps.append,
        )
        calls = {"n": 0}

        def limited():
            calls["n"] += 1
            if calls["n"] == 1:
                raise ProviderRateLimitError(
                    "429", context={"retry_after": 2.0}
                )
            return "ok"

        assert retrier.run(limited) == "ok"
        assert sleeps == [2.0]

    def test_context_attached_on_circuit_open(self):
        from omar_ai.reliability import CircuitBreaker

        breaker = CircuitBreaker(failure_threshold=2, recovery_seconds=60.0)
        breaker.on_failure()
        breaker.on_failure()
        retrier = Retrier(breaker=breaker, policy=RetryPolicy(
            max_attempts=1, jitter=0.0
        ))
        with pytest.raises(Exception) as ei:
            retrier.run(lambda: "never", context={"provider": "x"})
        assert "CIRCUIT_OPEN" in str(ei.value) or "circuit" in str(
            ei.value
        ).lower()


class TestRateLimiter:
    def test_allows_within_window(self):
        limiter = SlidingWindowRateLimiter(5, 60.0)
        for _ in range(5):
            assert limiter.try_acquire() is True

    def test_blocks_over_limit(self):
        limiter = SlidingWindowRateLimiter(2, 60.0)
        assert limiter.try_acquire()
        assert limiter.try_acquire()
        assert limiter.try_acquire() is False
        assert limiter.wait_time() > 0

    def test_window_slides(self):
        import time as _time

        limiter = SlidingWindowRateLimiter(1, 0.05)
        assert limiter.try_acquire()
        assert limiter.try_acquire() is False
        _time.sleep(0.06)
        assert limiter.try_acquire() is True


class TestCancellation:
    def test_token_starts_uncancelled(self):
        token = CancellationToken()
        assert token.is_cancelled() is False
        token.raise_if_cancelled()  # no raise

    def test_cancelled_token_raises(self):
        token = CancellationToken()
        token.cancel()
        assert token.is_cancelled() is True
        with pytest.raises(RequestCancelledError):
            token.raise_if_cancelled({"correlation_id": "c"})

    def test_cancel_before_provider_call(self):
        from tests.ai_utils import inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            token = CancellationToken()
            token.cancel()
            with pytest.raises(RequestCancelledError):
                inf.complete(ChatRequest.of("hi", cancel_token=token))
        finally:
            engine.stop()

    def test_cancel_mid_retry_loop(self):
        token = CancellationToken()
        retrier = Retrier(
            policy=RetryPolicy(max_attempts=5, base_delay=0.1, jitter=0.0),
            sleep=lambda s: token.cancel(),  # cancel during backoff
        )
        calls = {"n": 0}

        def flaky():
            calls["n"] += 1
            token.raise_if_cancelled()
            raise ProviderServerError("again", context={})

        with pytest.raises(RequestCancelledError):
            retrier.run(flaky)
        assert calls["n"] <= 2  # stopped promptly, not 5 attempts

    def test_service_cancellation_emits_event(self):
        from tests.ai_utils import engine_with_events

        engine, captured = engine_with_events()
        try:
            inf = engine.get_service("ai.inference")
            token = CancellationToken()
            token.cancel()
            with pytest.raises(RequestCancelledError):
                inf.complete(ChatRequest.of("x", cancel_token=token))
            topics = [t for t, _ in captured]
            assert "ai.request.cancelled" in topics
        finally:
            engine.stop()


class TestTimeouts:
    def test_request_timeout_passed_to_provider(self):
        from tests.ai_utils import inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            inf.complete(ChatRequest.of("hi", timeout_seconds=3.5))
            provider = engine.get_service("ai.providers").get("mock")
            last = provider.calls[-1]
            assert last.timeout_seconds == 3.5
        finally:
            engine.stop()

    def test_timeout_error_is_retryable(self):
        retrier = Retrier(
            policy=RetryPolicy(max_attempts=3, base_delay=0.0, jitter=0.0),
            sleep=lambda s: None,
        )
        calls = {"n": 0}

        def timeouts():
            calls["n"] += 1
            if calls["n"] < 3:
                raise ProviderTimeoutError("slow", context={})
            return "finally"

        assert retrier.run(timeouts) == "finally"
        assert calls["n"] == 3
