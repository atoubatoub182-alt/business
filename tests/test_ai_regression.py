"""Group 16/17 — Phase 1.1 regression guard + AI performance &
concurrency measurements.

The full Phase 1.1 suite (tests/test_*.py excluding test_ai_*) is the
authoritative regression (435 tests). This file adds a fast smoke that
fails loudly if the core surface moved under Phase 1.2, plus latency
and concurrency bounds for the AI layer.
"""

from __future__ import annotations

import threading
import time

import pytest

from omar_ai import ChatRequest, Complexity, TaskType
from tests.ai_utils import general, inference, make_engine


class TestPhase11Regression:
    def test_core_package_imports_cleanly(self):
        import omar_core

        assert omar_core.__version__ == "1.0.0"

    def test_core_modules_present(self):
        import omar_core

        for mod in (
            "registry", "events", "config", "dependencies", "manager",
            "engine", "module", "context", "health", "errors",
            "lifecycle", "versioning", "redaction", "logging",
        ):
            assert hasattr(omar_core, mod) or __import__(
                f"omar_core.{mod}", fromlist=["x"]
            ), mod

    def test_core_engine_smoke_cycle(self):
        from omar_core import CoreEngine

        engine = CoreEngine()
        engine.start()
        assert engine.state.value in ("RUNNING", "DEGRADED")
        engine.stop()
        assert engine.state.value == "STOPPED"

    def test_event_bus_roundtrip_unchanged(self):
        from omar_core import CoreEngine

        engine = CoreEngine()
        seen = []
        engine.events.subscribe("phase11.still.works",
                                lambda ev: seen.append(ev.payload))
        engine.events.emit("phase11.still.works", {"ok": True})
        assert seen and seen[0]["ok"] is True

    def test_service_registry_singleton_scope_unchanged(self):
        from omar_core import CoreEngine, ServiceLifetime

        engine = CoreEngine()
        calls = {"n": 0}

        def factory():
            calls["n"] += 1
            return object()

        engine.registry.register(
            "demo.singleton", factory,
            lifetime=ServiceLifetime.SINGLETON, owner="core",
        )
        a = engine.registry.resolve("demo.singleton")
        b = engine.registry.resolve("demo.singleton")
        assert a is b
        assert calls["n"] == 1

    def test_ai_does_not_modify_core_behaviour(self):
        """Importing omar_ai must not change omar_core exports."""
        import omar_core

        before = set(dir(omar_core))
        import omar_ai  # noqa: F401

        after = set(dir(omar_core))
        assert before == after


class TestPerformance:
    """Loose bounds (CI-safe): catches pathological regressions only."""

    def test_complete_latency_bounded(self):
        engine = make_engine()
        try:
            inf = inference(engine)
            # warmup
            inf.complete(general("warmup"))
            started = time.perf_counter()
            n = 100
            for i in range(n):
                inf.complete(ChatRequest.of(f"bench {i}"))
            elapsed = time.perf_counter() - started
            per_call_ms = (elapsed / n) * 1000
            assert per_call_ms < 50, f"too slow: {per_call_ms:.2f} ms/call"
        finally:
            engine.stop()

    def test_route_only_latency_bounded(self):
        engine = make_engine()
        try:
            inf = inference(engine)
            router = engine.get_service("ai.router")
            registry = engine.get_service("ai.providers")
            req = general("routing bench")
            started = time.perf_counter()
            for _ in range(200):
                router.route(req, registry)
            elapsed = time.perf_counter() - started
            assert elapsed < 1.0, f"routing too slow: {elapsed:.3f}s"
        finally:
            engine.stop()

    def test_concurrent_completions_are_consistent(self):
        engine = make_engine()
        try:
            inf = inference(engine)
            results: list = []
            errors: list = []
            lock = threading.Lock()

            def worker(idx: int):
                try:
                    r = inf.complete(ChatRequest.of(f"worker {idx}"))
                    with lock:
                        results.append(r)
                except BaseException as exc:  # noqa: BLE001
                    with lock:
                        errors.append(exc)

            threads = [
                threading.Thread(target=worker, args=(i,))
                for i in range(16)
            ]
            started = time.perf_counter()
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
            elapsed = time.perf_counter() - started
            assert not errors, errors[:3]
            assert len(results) == 16
            # every result is well-formed
            assert all(r.text for r in results)
            assert all(r.correlation_id for r in results)
            # bounded wall time (no deadlocks/leaks)
            assert elapsed < 10.0, f"concurrent run too slow: {elapsed}s"
            # monitor accounts for all 16 requests
            snap = inf.status()["monitor"]
            assert snap["requests_total"] >= 16
        finally:
            engine.stop()

    def test_concurrent_mixed_success_and_failure(self):
        from omar_ai.errors import ProviderServerError

        cfg = {
            "providers": [
                {"id": "flaky", "kind": "mock",
                 "models": ["mock-standard"],
                 "fail_times": 999,
                 "fail_with": ProviderServerError("blip", context={})},
                {"id": "stable", "kind": "mock",
                 "models": ["mock-economy"]},
            ],
            "model_tiers": {"mock-standard": "standard",
                            "mock-economy": "economy"},
            "retry": {"max_attempts": 1},
            "routing": {"allow_fallback": False},
            "breaker": {"failure_threshold": 100,
                        "recovery_seconds": 60.0},
        }
        engine = make_engine(cfg)
        try:
            inf = inference(engine)
            outcomes: list[str] = []
            lock = threading.Lock()

            def worker(idx: int):
                # even workers hit the dead provider, odd ones succeed
                model = (
                    "mock-standard" if idx % 2 == 0 else "mock-economy"
                )
                try:
                    inf.complete(ChatRequest.of(
                        f"mixed {idx}", model=model
                    ))
                    tag = "ok"
                except BaseException:  # noqa: BLE001
                    tag = "failed"
                with lock:
                    outcomes.append(tag)

            threads = [
                threading.Thread(target=worker, args=(i,))
                for i in range(8)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=30)
            assert len(outcomes) == 8
            assert outcomes.count("failed") == 4
            assert outcomes.count("ok") == 4
            assert engine.state.value in ("RUNNING", "DEGRADED")
        finally:
            engine.stop()

    def test_cache_hit_latency_bounded(self):
        engine = make_engine()
        try:
            inf = inference(engine)
            req = general("cache bench")
            inf.complete(req)
            started = time.perf_counter()
            for _ in range(100):
                inf.complete(req)
            elapsed = time.perf_counter() - started
            per_hit_ms = (elapsed / 100) * 1000
            assert per_hit_ms < 10, f"cache too slow: {per_hit_ms:.2f} ms"
        finally:
            engine.stop()

    def test_memory_stable_over_many_requests(self):
        import gc

        engine = make_engine()
        try:
            inf = inference(engine)
            gc.collect()
            for i in range(300):
                inf.complete(ChatRequest.of(f"mem {i}"))
            gc.collect()
            # bounded structures: logs, records, cache all capped
            snap = inf.status()
            assert snap["monitor"]["logs_retained"] <= 1000
            cache_snap = engine.get_service("ai.cache").snapshot()
            assert cache_snap["size"] <= cache_snap["max_entries"]
            assert snap["dedup_inflight"] == 0
        finally:
            engine.stop()

    def test_no_thread_leaks_after_stop(self):
        before = threading.active_count()
        engine = make_engine()
        inf = inference(engine)
        inf.complete(general("leak check"))
        engine.stop()
        time.sleep(0.1)
        after = threading.active_count()
        # allow tiny jitter from unrelated runtime threads
        assert after <= before + 1, f"threads leaked: {before} -> {after}"
