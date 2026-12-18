"""Performance smoke tests with generous thresholds.

These are regression guards, not benchmarks: thresholds are loose so
they never flake on slow CI, but they catch accidental O(n^2) blowups.
Measured values are printed for the engineering report (run with ``-s``).
"""

import time

import pytest

from omar_core import (
    Config,
    CoreEngine,
    DependencyManager,
    DependencySpec,
    ServiceRegistry,
)

from conftest import scripted_module


def _timed(fn, *args, **kwargs):
    start = time.perf_counter()
    result = fn(*args, **kwargs)
    return result, (time.perf_counter() - start) * 1000.0


class TestStartupPerformance:
    def test_large_startup_is_fast(self, capsys):
        engine = CoreEngine({"core": {"log_level": "CRITICAL"}})
        # 300 modules: chains of 10 with cross links.
        for i in range(300):
            deps = []
            if i >= 10:
                deps.append(DependencySpec(f"mod.m{i - 10}"))
            if i >= 3 and i % 7 == 0:
                deps.append(DependencySpec(f"mod.m{i - 3}"))
            engine.register_module(
                scripted_module(f"mod.m{i}", deps=tuple(deps))
            )
        _, start_ms = _timed(engine.start)
        assert engine.state.value == "RUNNING"
        # 300 modules should start well under 2 seconds.
        assert start_ms < 2000, f"startup took {start_ms:.1f} ms"
        print(f"\n[perf] 300-module startup: {start_ms:.1f} ms")
        _, stop_ms = _timed(engine.stop)
        assert stop_ms < 2000, f"shutdown took {stop_ms:.1f} ms"
        print(f"[perf] 300-module shutdown: {stop_ms:.1f} ms")

    def test_repeated_start_stop_overhead(self):
        engine = CoreEngine({"core": {"log_level": "CRITICAL"}})
        for i in range(50):
            engine.register_module(scripted_module(f"mod.m{i}"))
        engine.start()
        _, cycle_ms = _timed(engine.restart)
        assert engine.state.value == "RUNNING"
        assert cycle_ms < 1000, f"restart cycle took {cycle_ms:.1f} ms"
        print(f"[perf] 50-module restart cycle: {cycle_ms:.1f} ms")
        engine.stop()


class TestRegistryPerformance:
    def test_singleton_lookup_is_cheap(self):
        reg = ServiceRegistry(max_services=10_000)
        for i in range(1000):
            reg.register(f"svc.s{i}", dict)
        reg.resolve("svc.s500")  # warm

        def hammer():
            for _ in range(10_000):
                reg.resolve("svc.s500")

        _, ms = _timed(hammer)
        assert ms < 500, f"10k singleton resolves took {ms:.1f} ms"
        print(f"[perf] 10k singleton resolves: {ms:.1f} ms")

    def test_registration_throughput(self):
        reg = ServiceRegistry(max_services=10_000)

        def register_many():
            for i in range(5000):
                reg.register(f"svc.r{i}", dict)

        _, ms = _timed(register_many)
        assert ms < 3000, f"5k registrations took {ms:.1f} ms"
        print(f"[perf] 5k service registrations: {ms:.1f} ms")


class TestDependencyPerformance:
    def test_plan_resolution_is_fast(self):
        dm = DependencyManager()
        for i in range(1000):
            deps = [DependencySpec(f"dep.m{i - 1}")] if i else []
            dm.add_node(f"dep.m{i}", "1.0.0", deps)
        _, first_ms = _timed(dm.resolve)
        print(f"[perf] 1000-node plan (first): {first_ms:.1f} ms")
        assert first_ms < 500

        def repeat():
            for _ in range(100):
                dm.resolve()

        _, ms = _timed(repeat)
        assert ms < 1000, f"100 plan resolutions took {ms:.1f} ms"
        print(f"[perf] 100 plan resolutions: {ms:.1f} ms")

    def test_cycle_detection_scales(self):
        dm = DependencyManager()
        for i in range(1000):
            deps = [DependencySpec(f"cyc.m{i - 1}")] if i else []
            dm.add_node(f"cyc.m{i}", "1.0.0", deps)
        _, ms = _timed(dm.find_cycles)
        assert ms < 500, f"cycle detection took {ms:.1f} ms"
        print(f"[perf] cycle detection over 1000 nodes: {ms:.1f} ms")

    def test_deterministic_plan_cost(self):
        # Building the same graph twice must produce identical orders
        # without measurable overhead divergence (safe DAG, deps always
        # point at lower indices).
        def build_dag():
            dm = DependencyManager()
            for i in range(500):
                deps = [DependencySpec(f"det.m{i // 2}")] if i else []
                if i and f"det.m{i // 2}" == f"det.m{i}":
                    deps = []
                dm.add_node(f"det.m{i}", "1.0.0", deps)
            return dm.resolve()

        p1, ms1 = _timed(build_dag)
        p2, ms2 = _timed(build_dag)
        assert p1.order == p2.order
        assert ms1 < 1000 and ms2 < 1000
        print(f"[perf] 500-node deterministic plan: {ms1:.1f} / {ms2:.1f} ms")


class TestEventPerformance:
    def test_emit_throughput(self):
        from omar_core import EventBus

        bus = EventBus(handler_limit=50)
        hits = []
        for i in range(10):
            bus.subscribe("perf.topic", hits.append)

        def hammer():
            for _ in range(1000):
                bus.emit("perf.topic", {"n": 1})

        _, ms = _timed(hammer)
        assert ms < 2000, f"1k emits x 10 handlers took {ms:.1f} ms"
        assert len(hits) == 10_000
        print(f"[perf] 1k emits x 10 handlers: {ms:.1f} ms")
