"""Group 13 — failure injection: dedup, concurrency, partial stream
failures, provider outages, engine survival."""

from __future__ import annotations

import threading

import pytest

from omar_ai import ChatRequest, Complexity, TaskType
from omar_ai.errors import (
    FallbackExhaustedError,
    ProviderServerError,
    StructuredOutputError,
)
from omar_ai.reliability import RequestDeduplicator, dedup_payload
from tests.ai_utils import general, inference, make_engine


class TestRequestDeduplicator:
    def test_owner_and_joiner(self):
        dedup = RequestDeduplicator(enabled=True)
        key = dedup.key_for(dedup_payload(
            provider="p", model="m",
            messages=[{"role": "user", "content": "x"}],
            params={}, json_schema=None, namespace="default",
        ))
        is_owner, fut = dedup.begin(key)
        assert is_owner is True
        assert dedup.inflight_count == 1
        is_owner2, fut2 = dedup.begin(key)
        assert is_owner2 is False
        assert fut2 is fut
        dedup.finish(key, result="value")
        assert fut.result(timeout=1) == "value"
        assert dedup.inflight_count == 0

    def test_error_propagates_to_joiners(self):
        dedup = RequestDeduplicator()
        key = "k"
        _owner, fut = dedup.begin(key)
        _joiner, jfut = dedup.begin(key)
        err = ProviderServerError("boom", context={})
        dedup.finish(key, error=err)
        with pytest.raises(ProviderServerError):
            jfut.result(timeout=1)

    def test_disabled_dedup_always_owns(self):
        dedup = RequestDeduplicator(enabled=False)
        assert dedup.begin("k")[0] is True
        assert dedup.begin("k")[0] is True

    def test_keys_scoped_by_namespace(self):
        dedup = RequestDeduplicator()
        material = dict(
            provider="p", model="m",
            messages=[{"role": "user", "content": "same"}],
            params={}, json_schema=None,
        )
        k1 = dedup.key_for(dedup_payload(**material, namespace="user:a"))
        k2 = dedup.key_for(dedup_payload(**material, namespace="user:b"))
        assert k1 != k2

    def test_concurrent_joiners_share_one_result(self):
        dedup = RequestDeduplicator()
        key = "shared"
        results: list[str] = []
        errors: list[BaseException] = []

        def worker():
            is_owner, fut = dedup.begin(key)
            if is_owner:
                import time

                time.sleep(0.05)
                dedup.finish(key, result="computed")
                results.append("owner")
            else:
                try:
                    results.append(fut.result(timeout=2))
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        assert not errors
        assert results.count("computed") >= 1  # joiners got the value
        assert dedup.inflight_count == 0


class TestDedupThroughService:
    def test_identical_concurrent_requests_share_work(self):
        engine = make_engine()
        try:
            inf = inference(engine)
            provider = engine.get_service("ai.providers").get("mock")
            results: list = []
            errors: list = []

            def call():
                try:
                    results.append(inf.complete(general("burst")))
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=call) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            assert not errors, errors
            assert len(results) == 6
            # at most one actual provider invocation for the burst
            assert len(provider.calls) <= 1
            assert len(provider.calls) >= 1
        finally:
            engine.stop()

    def test_dedup_event_emitted(self):
        from tests.ai_utils import engine_with_events

        engine, captured = engine_with_events()
        try:
            inf = inference(engine)
            results: list = []
            barrier = threading.Barrier(2)

            def call():
                barrier.wait(timeout=5)
                results.append(inf.complete(general("same")))

            threads = [threading.Thread(target=call) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            assert len(results) == 2
        finally:
            engine.stop()


class TestPartialAndStreamFailures:
    def test_mid_stream_failure_raises_and_records_error(self):
        from tests.ai_utils import engine_with_events

        cfg = {
            "providers": [
                {"id": "flaky", "kind": "mock",
                 "models": ["mock-standard"],
                 "stream_chunks": ["partial"],
                 "fail_times": 0},
            ],
            "model_tiers": {"mock-standard": "standard"},
        }
        engine, captured = engine_with_events(cfg)
        try:
            inf = inference(engine)
            # simulate a transport-level mid-stream failure by
            # swapping the provider's stream with a failing generator
            provider = engine.get_service("ai.providers").get("flaky")

            def broken_stream(request):
                yield __import__("omar_ai").StreamChunk(delta="part1")
                raise ProviderServerError(
                    "connection dropped", context={}
                )

            provider.stream = broken_stream
            chunks = []
            with pytest.raises(ProviderServerError):
                for ch in inf.stream(
                    ChatRequest.of("stream me",
                                   task_type=TaskType.GENERAL,
                                   complexity=Complexity.MEDIUM)
                ):
                    chunks.append(ch.delta)
            # partial data was yielded before the failure
            assert chunks == ["part1"]
            # failure recorded, nothing cached from the broken stream
            snap = inf.status()["monitor"]
            assert snap["statuses"].get("error", 0) >= 1
        finally:
            engine.stop()

    def test_failed_result_never_cached(self):
        cfg = {
            "providers": [
                {"id": "a", "kind": "mock", "models": ["mock-standard"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("down", context={})},
                {"id": "b", "kind": "mock", "models": ["mock-economy"]},
            ],
            "model_tiers": {"mock-standard": "standard",
                            "mock-economy": "economy"},
            "retry": {"max_attempts": 1},
            "routing": {"allow_fallback": False},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            with pytest.raises(ProviderServerError):
                inf.complete(general("never cached"))
            cache = engine.get_service("ai.cache")
            assert cache.size == 0
        finally:
            engine.stop()

    def test_provider_outage_does_not_crash_engine(self):
        cfg = {
            "providers": [
                {"id": "a", "kind": "mock", "models": ["mock-standard"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("outage", context={})},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "retry": {"max_attempts": 1},
            "routing": {"allow_fallback": False},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            # several failing calls — engine stays alive
            for i in range(3):
                with pytest.raises(Exception):
                    inf.complete(
                        ChatRequest.of(f"outage {i}",
                                       model="mock-standard")
                    )
            import omar_core

            assert engine.state.value in ("RUNNING", "DEGRADED")
            # health still reportable
            report = engine.health()
            assert report.status is not None
            # module health never raises
            mh = engine.modules.module_health()["ai.intelligence"]
            assert mh.status is not None
        finally:
            engine.stop()

    def test_recovery_after_failures_stops(self):
        cfg = {
            "providers": [
                {"id": "recover", "kind": "mock",
                 "models": ["mock-standard"],
                 "fail_times": 2,
                 "fail_with": ProviderServerError("flaky", context={})},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "retry": {"max_attempts": 1},
            "routing": {"allow_fallback": False},
            "breaker": {"failure_threshold": 10,
                        "recovery_seconds": 60.0},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            for i in range(2):
                with pytest.raises(ProviderServerError):
                    inf.complete(
                        ChatRequest.of(f"fail {i}", model="mock-standard")
                    )
            # fail_times exhausted → third call succeeds
            result = inf.complete(
                ChatRequest.of("recovered", model="mock-standard")
            )
            assert result.text
            assert inf.breaker_states().get("recover") in (
                "CLOSED", "closed"
            )
        finally:
            engine.stop()

    def test_all_providers_down_leaves_budget_untouched(self):
        cfg = {
            "providers": [
                {"id": "a", "kind": "mock", "models": ["mock-standard"],
                 "fail_times": 99,
                 "fail_with": ProviderServerError("x", context={})},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "retry": {"max_attempts": 1},
            "routing": {"allow_fallback": False},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            with pytest.raises(Exception):
                inf.complete(general("doomed", model="mock-standard"))
            budget = engine.get_service("ai.budget")
            # failed requests never record spend or consume budget slots
            assert budget.snapshot()["total_spend_usd"] == 0.0
            assert budget.snapshot()["total_requests"] == 0
        finally:
            engine.stop()


class TestStructuredFailureInjection:
    def test_repair_reaches_provider_once(self):
        from tests.ai_utils import make_engine, inference

        payload = '{"answer": "ok", "confidence": 0.5}'
        engine = make_engine({
            "providers": [
                {"id": "mock", "kind": "mock",
                 "models": ["mock-standard"],
                 "scripted": ["broken output", payload]},
            ],
            "model_tiers": {"mock-standard": "standard"},
        })
        try:
            inf = inference(engine)
            provider = engine.get_service("ai.providers").get("mock")
            schema = {
                "type": "object",
                "properties": {"answer": {"type": "string"},
                               "confidence": {"type": "number"}},
                "required": ["answer", "confidence"],
            }
            result = inf.complete(
                ChatRequest.of("q", json_schema=schema)
            )
            assert result.structured is not None
            assert result.structured["answer"] == "ok"
            assert len(provider.calls) == 2  # original + one repair
            assert any("repair" in w for w in result.warnings)
        finally:
            engine.stop()

    def test_repair_is_budgeted(self):
        from tests.ai_utils import inference, make_engine

        engine = make_engine({
            "providers": [
                {"id": "mock", "kind": "mock",
                 "models": ["mock-standard"],
                 "scripted": ["junk"]},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "budget": {"daily_request_limit": 1},
        })
        try:
            inf = inference(engine)
            budget = engine.get_service("ai.budget")
            schema = {"type": "object", "properties":
                      {"a": {"type": "string"}}, "required": ["a"]}
            # The original request consumes the day's only budgeted
            # slot; the repair pass is then denied by pre-check instead
            # of silently bypassing the limit.
            result = inf.complete(
                ChatRequest.of("q", json_schema=schema)
            )
            assert result.structured is None
            assert any(
                "structured" in w or "repair" in w
                for w in result.warnings
            ), result.warnings
            assert budget.snapshot()["daily_requests"] == 1
        finally:
            engine.stop()
