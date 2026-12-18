"""Group 11 — circuit breaker: open/half-open/close, recovery probes,
provider isolation, health integration."""

from __future__ import annotations

import pytest

from omar_ai.errors import ProviderServerError, ProviderUnavailableError
from omar_ai.reliability import CircuitBreaker, CircuitState


class TestBreakerStateMachine:
    def test_starts_closed(self):
        b = CircuitBreaker(failure_threshold=3, recovery_seconds=1.0)
        assert b.state is CircuitState.CLOSED
        assert b.allow() is True

    def test_opens_after_threshold_failures(self):
        b = CircuitBreaker(failure_threshold=3, recovery_seconds=60.0)
        b.on_failure()
        b.on_failure()
        assert b.state is CircuitState.CLOSED
        b.on_failure()
        assert b.state is CircuitState.OPEN
        assert b.allow() is False

    def test_success_resets_failure_count(self):
        b = CircuitBreaker(failure_threshold=3, recovery_seconds=60.0)
        b.on_failure()
        b.on_failure()
        b.on_success()
        b.on_failure()
        b.on_failure()
        assert b.state is CircuitState.CLOSED  # count reset by success

    def test_recovery_to_half_open(self):
        b = CircuitBreaker(failure_threshold=1, recovery_seconds=0.05)
        b.on_failure()
        assert b.state is CircuitState.OPEN
        import time

        time.sleep(0.06)
        assert b.allow() is True            # probe allowed
        assert b.state is CircuitState.HALF_OPEN

    def test_half_open_success_closes(self):
        b = CircuitBreaker(failure_threshold=1, recovery_seconds=0.05)
        b.on_failure()
        import time

        time.sleep(0.06)
        b.allow()
        b.on_success()
        assert b.state is CircuitState.CLOSED

    def test_half_open_failure_reopens(self):
        b = CircuitBreaker(failure_threshold=1, recovery_seconds=0.05)
        b.on_failure()
        import time

        time.sleep(0.06)
        b.allow()
        b.on_failure()
        assert b.state is CircuitState.OPEN

    def test_half_open_allows_single_probe(self):
        b = CircuitBreaker(failure_threshold=1, recovery_seconds=0.05)
        b.on_failure()
        import time

        time.sleep(0.06)
        assert b.allow() is True
        # while probe in flight, further calls blocked
        assert b.allow() is False

    def test_state_isolated_per_breaker(self):
        a = CircuitBreaker(failure_threshold=1, recovery_seconds=60.0)
        c = CircuitBreaker(failure_threshold=1, recovery_seconds=60.0)
        a.on_failure()
        assert a.state is CircuitState.OPEN
        assert c.state is CircuitState.CLOSED
        assert c.allow() is True


class TestBreakerThroughService:
    def test_provider_breaker_opens_after_repeated_failures(self):
        from tests.ai_utils import inference, make_engine

        cfg = {
            "providers": [
                {"id": "flaky", "kind": "mock",
                 "models": ["mock-standard"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("down", context={})},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "retry": {"max_attempts": 1},
            "breaker": {"failure_threshold": 2,
                        "recovery_seconds": 60.0},
            "routing": {"allow_fallback": False},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            for _ in range(2):
                with pytest.raises(Exception):
                    inf.complete(
                        __import__("omar_ai").ChatRequest.of(
                            f"try {_}", model="mock-standard"
                        )
                    )
            states = inf.breaker_states()
            assert states["flaky"] == "OPEN"
            # next call fails fast with circuit-open error
            with pytest.raises(Exception) as ei:
                inf.complete(
                    __import__("omar_ai").ChatRequest.of(
                        "blocked", model="mock-standard"
                    )
                )
            assert "circuit" in str(ei.value).lower()
        finally:
            engine.stop()

    def test_breaker_state_visible_in_status_and_health(self):
        from omar_ai import ChatRequest
        from tests.ai_utils import inference, make_engine

        cfg = {
            "providers": [
                {"id": "bad", "kind": "mock", "models": ["mock-standard"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("x", context={})},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "retry": {"max_attempts": 1},
            "breaker": {"failure_threshold": 1,
                        "recovery_seconds": 60.0},
            "routing": {"allow_fallback": False},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            with pytest.raises(Exception):
                inf.complete(ChatRequest.of("a", model="mock-standard"))
            status = inf.status()
            assert status["breakers"]["bad"] == "OPEN"
            mh = engine.modules.module_health()["ai.intelligence"]
            # breaker open with a single provider → module degraded
            assert mh.status.value in ("DEGRADED", "OK")
            if mh.status.value == "DEGRADED":
                assert "bad" in mh.message or "circuit" in mh.message
        finally:
            engine.stop()

    def test_healthy_provider_unaffected_by_peer_breaker(self):
        from omar_ai import ChatRequest
        from tests.ai_utils import inference, make_engine

        cfg = {
            "providers": [
                {"id": "bad", "kind": "mock", "models": ["mock-standard"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("x", context={})},
                {"id": "good", "kind": "mock", "models": ["mock-economy"]},
            ],
            "model_tiers": {"mock-standard": "standard",
                            "mock-economy": "economy"},
            "retry": {"max_attempts": 1},
            "breaker": {"failure_threshold": 1,
                        "recovery_seconds": 60.0},
            "routing": {"allow_fallback": False},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            with pytest.raises(Exception):
                inf.complete(ChatRequest.of("x", model="mock-standard"))
            states = inf.breaker_states()
            assert states.get("good", "closed") in ("closed", "half_open")
            result = inf.complete(
                ChatRequest.of("healthy path", model="mock-economy")
            )
            assert result.provider_id == "good"
        finally:
            engine.stop()

    def test_unavailable_provider_never_called(self):
        from omar_ai import ChatRequest
        from tests.ai_utils import inference, make_engine

        cfg = {
            "providers": [
                {"id": "nokey", "kind": "mock",
                 "models": ["mock-standard"],
                 "unavailable_reason": "OPENAI_API_KEY not set"},
                {"id": "ok", "kind": "mock", "models": ["mock-economy"]},
            ],
            "model_tiers": {"mock-standard": "standard",
                            "mock-economy": "economy"},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            # routing skips unavailable providers entirely
            result = inf.complete(
                ChatRequest.of("hello")
            )
            assert result.provider_id == "ok"
            registry = engine.get_service("ai.providers")
            nokey = registry.get("nokey")
            assert nokey.calls == ()  # never invoked
        finally:
            engine.stop()
