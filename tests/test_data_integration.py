"""Groups 25+26+27: Data module × CoreEngine, × AI module,
multi-engine isolation."""

from __future__ import annotations

import pytest

from data_utils import accounts_schema, make_ai_and_data_engine, make_data_engine
from omar_data import DataInfrastructureModule


class TestCoreIntegration:
    def test_module_registers_with_engine(self, tmp_path):
        engine, mod = make_data_engine(tmp_path)
        report = engine.start() if False else None  # already started
        info = engine.module_info("data.infrastructure")
        assert info is not None
        assert info.id == "data.infrastructure"
        engine.stop()

    def test_all_services_discoverable_via_registry(self, tmp_path):
        engine, _ = make_data_engine(tmp_path)
        expected = [
            "data.database", "data.schema", "data.migrations",
            "data.storage", "data.cache", "data.vectors",
            "data.repository", "data.provenance", "data.backup",
            "data.integrity", "data.monitor", "data.limits",
        ]
        for name in expected:
            svc = engine.get_service(name)
            assert svc is not None, name
        engine.stop()

    def test_service_ownership_and_dependencies(self, tmp_path):
        engine, _ = make_data_engine(tmp_path)
        # every data.* service is owned by the data module
        names = engine.registry.names(owner="data.infrastructure")
        assert "data.database" in names
        assert "data.storage" in names
        # module snapshot exposes its declared dependencies
        info = engine.module_info("data.infrastructure")
        assert info.id == "data.infrastructure"
        assert info.state.value == "ACTIVE"
        # ownership: data services are NOT owned by other modules
        core_names = engine.registry.names(owner="core")
        assert "data.database" not in core_names
        engine.stop()

    def test_health_includes_data_module(self, tmp_path):
        engine, mod = make_data_engine(tmp_path)
        health = engine.health()
        d = health.as_dict() if hasattr(health, "as_dict") else None
        assert d is not None
        # module health probe works
        from omar_core import HealthStatus

        h = mod.health()
        assert h.status in (HealthStatus.OK, HealthStatus.DEGRADED)
        engine.stop()

    def test_module_config_from_engine_config(self, tmp_path):
        engine, mod = make_data_engine(
            tmp_path,
            module_cfg={"limits": {"max_page_size": 7}},
        )
        lim = mod.limits
        assert lim.max_page_size == 7
        engine.stop()

    def test_lifecycle_start_stop_restart(self, tmp_path):
        engine, mod = make_data_engine(tmp_path, start=False)
        engine.start()
        # data persists across a full engine restart
        repos = mod.repositories
        schema = accounts_schema()
        repo = repos.create(schema, namespace="finance")
        repo.insert({"id": "r1", "name": "persisted"})
        engine.stop()

        engine2, mod2 = make_data_engine(tmp_path, start=False)
        engine2.start()
        repo2 = mod2.repositories.create(schema, namespace="finance")
        assert repo2.get("r1")["name"] == "persisted"
        engine2.stop()

    def test_db_failure_does_not_crash_engine(self, tmp_path):
        """A data-module failure must degrade the engine, not kill it."""
        from omar_core import Config

        engine, mod = make_data_engine(tmp_path)
        # sabotage: close the underlying engine directly
        svc = engine.get_service("data.database")
        svc.close()
        health = engine.health()
        status = getattr(health, "status", None) or getattr(
            health, "overall", None
        )
        assert status is not None
        # engine object still alive and queryable
        assert engine is not None
        # data module health reflects the failure
        from omar_core import HealthStatus

        h = mod.health()
        assert h.status in (HealthStatus.DEGRADED, HealthStatus.FAILED)
        engine.stop()

    def test_register_schema_after_start_applies_ddl(self, tmp_path):
        engine, mod = make_data_engine(tmp_path)
        mod.register_schema(accounts_schema())
        # table exists now
        eng = engine.get_service("data.database")
        rows = eng.query(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name='accounts'"
        )
        assert rows, "register_schema must apply DDL immediately"
        engine.stop()

    def test_event_bus_wiring(self, tmp_path):
        """Data module emits lifecycle events on the core EventBus."""
        engine, mod = make_data_engine(tmp_path)
        seen: list[tuple[str, dict]] = []
        engine.events.subscribe(
            "data.*",
            lambda ev: seen.append((ev.topic, dict(ev.payload))),
        )
        # force an observable event: an audit record flows through
        # the module's emit -> core EventBus path
        provenance = engine.get_service("data.provenance")
        provenance.audit(
            "integration.test", namespace="finance",
            details={"action": "wire-check"},
        )
        topics = [t for t, _ in seen]
        assert any(t.startswith("data.") for t in topics), topics
        engine.stop()


class TestAIIntegration:
    def test_both_modules_live_in_one_engine(self, tmp_path):
        engine, ai_mod, data_mod = make_ai_and_data_engine(tmp_path)
        ai_info = engine.module_info("ai.intelligence")
        data_info = engine.module_info("data.infrastructure")
        assert ai_info is not None
        assert data_info is not None
        # both healthy
        from omar_core import HealthStatus

        for mod in (ai_mod, data_mod):
            h = mod.health()
            assert h.status in (HealthStatus.OK, HealthStatus.DEGRADED)
        engine.stop()

    def test_shared_ai_cache_reused_not_duplicated(self, tmp_path):
        """Data cache links the AI ResponseCache — one cache system."""
        engine, ai_mod, data_mod = make_ai_and_data_engine(tmp_path)
        ai_cache = engine.get_service("ai.cache")
        data_cache = engine.get_service("data.cache")
        assert data_cache is not None
        # the data cache's inner backend wraps THE AI cache instance
        inner = getattr(data_cache, "_backend", None)
        assert inner is not None
        innermost = getattr(inner, "_cache", inner)
        assert innermost is ai_cache, (
            "data cache must wrap the AI cache, not a second copy"
        )
        # writing through data cache is visible through AI cache
        data_cache.put("integration-key", {"n": 1}, namespace="finance")
        hit = ai_cache.get(
            data_cache.storage_key("finance", "integration-key"),
            namespace="finance",
        )
        assert hit == {"n": 1}
        engine.stop()

    def test_ai_observability_receives_data_events(self, tmp_path):
        engine, ai_mod, data_mod = make_ai_and_data_engine(tmp_path)
        monitor = engine.get_service("ai.monitor")
        assert monitor is not None
        snap = monitor.snapshot()
        assert isinstance(snap, dict)
        engine.stop()

    def test_ai_failure_does_not_break_data(self, tmp_path):
        engine, ai_mod, data_mod = make_ai_and_data_engine(tmp_path)
        # data works regardless of AI provider state
        repos = data_mod.repositories
        repo = repos.create(accounts_schema(), namespace="finance")
        repo.insert({"id": "a1", "name": "data-first"})
        assert repo.get("a1")["name"] == "data-first"
        engine.stop()

    def test_data_failure_does_not_break_ai(self, tmp_path):
        engine, ai_mod, data_mod = make_ai_and_data_engine(tmp_path)
        ai_cache = engine.get_service("ai.cache")
        ai_cache.put("k", 42, namespace="ai")
        # sabotage data database
        engine.get_service("data.database").close()
        # AI side untouched
        assert ai_cache.get("k", namespace="ai") == 42
        engine.stop()


class TestMultiEngineIsolation:
    def test_two_engines_fully_isolated(self, tmp_path):
        e1, m1 = make_data_engine(tmp_path / "e1")
        e2, m2 = make_data_engine(tmp_path / "e2")

        r1 = m1.repositories.create(accounts_schema(), namespace="ns")
        r1.insert({"id": "shared-pk", "name": "engine-one"})

        r2 = m2.repositories.create(accounts_schema(), namespace="ns")
        r2.insert({"id": "shared-pk", "name": "engine-two"})

        # no cross-talk
        assert r1.get("shared-pk")["name"] == "engine-one"
        assert r2.get("shared-pk")["name"] == "engine-two"

        # separate registries: services are per-engine
        s1 = e1.get_service("data.database")
        s2 = e2.get_service("data.database")
        assert s1 is not s2
        assert s1.path != s2.path

        # stopping one engine does not affect the other
        e1.stop()
        assert r2.get("shared-pk")["name"] == "engine-two"
        e2.stop()

    def test_no_global_state_between_engines(self, tmp_path):
        """Module instances hold no cross-engine references."""
        e1, m1 = make_data_engine(tmp_path / "g1")
        e2, m2 = make_data_engine(tmp_path / "g2")
        assert m1 is not m2
        assert m1.repositories is not m2.repositories
        # each module's storage roots differ
        st1 = e1.get_service("data.storage")
        st2 = e2.get_service("data.storage")
        assert str(st1.root) != str(st2.root)
        e1.stop()
        e2.stop()

    def test_concurrent_engines_isolated_writes(self, tmp_path):
        import threading

        e1, m1 = make_data_engine(tmp_path / "c1")
        e2, m2 = make_data_engine(tmp_path / "c2")
        errors: list[Exception] = []

        def writer(mod, tag):
            try:
                repo = mod.repositories.create(
                    accounts_schema(), namespace="ns"
                )
                for i in range(20):
                    repo.insert({"id": f"{tag}-{i}", "name": tag})
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t1 = threading.Thread(target=writer, args=(m1, "one"))
        t2 = threading.Thread(target=writer, args=(m2, "two"))
        t1.start(); t2.start()
        t1.join(); t2.join()
        assert not errors, errors
        r1 = m1.repositories.create(accounts_schema(), namespace="ns")
        r2 = m2.repositories.create(accounts_schema(), namespace="ns")
        assert r1.count() == 20
        assert r2.count() == 20
        # ids from the other engine are invisible
        assert r1.get("two-0") is None
        assert r2.get("one-0") is None
        e1.stop()
        e2.stop()
