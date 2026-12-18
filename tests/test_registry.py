"""Service Registry tests: lifetimes, duplicates, validation, removal."""

import threading

import pytest

from omar_core import EventBus, ServiceLifetime, ServiceRegistry, ServiceState
from omar_core.errors import (
    DuplicateServiceError,
    ServiceError,
    ServiceNotFoundError,
    ServiceResolutionError,
    ServiceValidationError,
)


class Closeable:
    def __init__(self, log=None, fail_close=False):
        self.closed = 0
        self.log = log
        self.fail_close = fail_close

    def close(self):
        if self.fail_close:
            raise RuntimeError("close failed")
        self.closed += 1
        if self.log is not None:
            self.log.append(self)


class TestRegistration:
    def test_register_and_describe(self):
        reg = ServiceRegistry()
        desc = reg.register("a.b", dict, owner="mod.a", metadata={"tier": "gold"})
        assert desc["name"] == "a.b"
        assert desc["owner"] == "mod.a"
        assert desc["lifetime"] == "SINGLETON"
        assert desc["state"] == "REGISTERED"
        assert reg.has("a.b")
        assert reg.names() == ("a.b",)

    def test_duplicate_registration_rejected(self):
        reg = ServiceRegistry()
        reg.register("svc.x", dict, owner="mod.a")
        with pytest.raises(DuplicateServiceError) as exc:
            reg.register("svc.x", list, owner="mod.b")
        assert exc.value.context["existing_owner"] == "mod.a"
        assert exc.value.context["owner"] == "mod.b"

    def test_explicit_replace_disposes_old(self):
        reg = ServiceRegistry()
        log = []
        reg.register("svc.x", lambda: Closeable(log), owner="mod.a")
        first = reg.resolve("svc.x")
        reg.register("svc.x", lambda: Closeable(log), owner="mod.b", replace=True)
        assert first.closed == 1
        assert reg.describe("svc.x")["owner"] == "mod.b"
        assert reg.resolve("svc.x") is not first

    @pytest.mark.parametrize("name", ["UPPER.name", "1bad", "has space", "", "a-" * 70])
    def test_invalid_names_rejected(self, name):
        reg = ServiceRegistry()
        with pytest.raises(ServiceValidationError):
            reg.register(name, dict)

    def test_non_callable_factory_rejected(self):
        reg = ServiceRegistry()
        with pytest.raises(ServiceValidationError):
            reg.register("svc.x", "not-callable")  # type: ignore[arg-type]

    def test_unknown_lifetime_rejected(self):
        reg = ServiceRegistry()
        with pytest.raises(ServiceValidationError):
            reg.register("svc.x", dict, lifetime="FOREVER")

    def test_empty_owner_rejected_when_required(self):
        reg = ServiceRegistry(require_owner=True)
        with pytest.raises(ServiceValidationError):
            reg.register("svc.x", dict, owner="  ")

    def test_reserved_prefix_enforced(self):
        reg = ServiceRegistry()
        reg.register("core.clock", dict, owner="core")  # core may
        with pytest.raises(ServiceValidationError) as exc:
            reg.register("core.other", dict, owner="mod.a")
        assert "reserved" in str(exc.value)
        # core.* names also blocked from replacement by modules
        with pytest.raises(ServiceValidationError):
            reg.register("core.clock", dict, owner="mod.a", replace=True)

    def test_service_limit(self):
        reg = ServiceRegistry(max_services=2)
        reg.register("svc.one", dict)
        reg.register("svc.two", dict)
        with pytest.raises(ServiceError) as exc:
            reg.register("svc.three", dict)
        assert exc.value.code == "SERVICE_LIMIT"

    def test_self_dependency_rejected(self):
        reg = ServiceRegistry()
        with pytest.raises(ServiceValidationError):
            reg.register("svc.x", dict, depends_on=["svc.x"])

    def test_invalid_dependency_name_rejected(self):
        reg = ServiceRegistry()
        with pytest.raises(ServiceValidationError):
            reg.register("svc.x", dict, depends_on=["BAD NAME"])

    def test_interface_must_be_class(self):
        reg = ServiceRegistry()
        with pytest.raises(ServiceValidationError):
            reg.register("svc.x", dict, interface="not-a-class")  # type: ignore[arg-type]


class TestLifetimes:
    def test_singleton_identity(self):
        reg = ServiceRegistry()
        reg.register("svc.s", dict)
        assert reg.resolve("svc.s") is reg.resolve("svc.s")
        assert reg.describe("svc.s")["resolve_count"] >= 2

    def test_transient_new_instance_each_resolve(self):
        reg = ServiceRegistry()
        reg.register("svc.t", dict, lifetime=ServiceLifetime.TRANSIENT)
        assert reg.resolve("svc.t") is not reg.resolve("svc.t")

    def test_scoped_per_scope_instances(self):
        reg = ServiceRegistry()
        reg.register("svc.sc", dict, lifetime=ServiceLifetime.SCOPED)
        reg.create_scope("module:a")
        reg.create_scope("module:b")
        a1 = reg.resolve("svc.sc", scope="module:a")
        a2 = reg.resolve("svc.sc", scope="module:a")
        b1 = reg.resolve("svc.sc", scope="module:b")
        assert a1 is a2
        assert a1 is not b1

    def test_scoped_requires_scope(self):
        reg = ServiceRegistry()
        reg.register("svc.sc", dict, lifetime=ServiceLifetime.SCOPED)
        with pytest.raises(ServiceResolutionError) as exc:
            reg.resolve("svc.sc")
        assert "scope" in str(exc.value)

    def test_scoped_unknown_scope(self):
        reg = ServiceRegistry()
        reg.register("svc.sc", dict, lifetime=ServiceLifetime.SCOPED)
        with pytest.raises(ServiceNotFoundError):
            reg.resolve("svc.sc", scope="module:ghost")

    def test_scope_disposal_closes_instances(self):
        reg = ServiceRegistry()
        log = []
        reg.register("svc.sc", lambda: Closeable(log), lifetime=ServiceLifetime.SCOPED)
        reg.create_scope("module:a")
        inst = reg.resolve("svc.sc", scope="module:a")
        removed, errors = reg.dispose_scope("module:a")
        assert removed == ("svc.sc",)
        assert errors == ()
        assert inst.closed == 1
        assert not reg.has_scope("module:a")
        # scope gone -> resolve fails
        with pytest.raises(ServiceNotFoundError):
            reg.resolve("svc.sc", scope="module:a")

    def test_scope_disposal_collects_cleanup_errors(self):
        reg = ServiceRegistry()
        reg.register(
            "svc.sc",
            lambda: Closeable(fail_close=True),
            lifetime=ServiceLifetime.SCOPED,
        )
        reg.create_scope("module:a")
        reg.resolve("svc.sc", scope="module:a")
        removed, errors = reg.dispose_scope("module:a")
        assert removed == ("svc.sc",)
        assert len(errors) == 1 and "close failed" in errors[0]
        assert not reg.has_scope("module:a")  # still fully disposed

    def test_duplicate_scope_is_idempotent(self):
        reg = ServiceRegistry()
        reg.create_scope("s")
        reg.create_scope("s")  # must not raise
        assert reg.has_scope("s")

    def test_invalid_scope_id(self):
        reg = ServiceRegistry()
        with pytest.raises(ServiceValidationError):
            reg.create_scope("")


class TestResolution:
    def test_missing_service(self):
        reg = ServiceRegistry()
        reg.register("svc.known", dict)
        with pytest.raises(ServiceNotFoundError) as exc:
            reg.resolve("svc.unknown")
        assert exc.value.context["available_sample"] == ["svc.known"]

    def test_try_resolve_returns_none_on_missing(self):
        reg = ServiceRegistry()
        assert reg.try_resolve("svc.nope") is None

    def test_dependency_chain_resolved_in_order(self):
        reg = ServiceRegistry()
        order = []

        def make(name):
            def factory():
                order.append(name)
                return {"name": name}
            return factory

        reg.register("svc.a", make("a"), depends_on=["svc.b"])
        reg.register("svc.b", make("b"), depends_on=["svc.c"])
        reg.register("svc.c", make("c"))
        result = reg.resolve("svc.a")
        assert result["name"] == "a"
        assert order == ["c", "b", "a"]

    def test_missing_service_dependency(self):
        reg = ServiceRegistry()
        reg.register("svc.a", dict, depends_on=["svc.ghost"])
        assert reg.missing_dependencies("svc.a") == ("svc.ghost",)
        with pytest.raises(ServiceNotFoundError) as exc:
            reg.resolve("svc.a")
        assert exc.value.context["service"] == "svc.ghost"

    def test_circular_service_dependencies(self):
        reg = ServiceRegistry()
        reg.register("svc.a", dict, depends_on=["svc.b"])
        reg.register("svc.b", dict, depends_on=["svc.a"])
        with pytest.raises(ServiceResolutionError) as exc:
            reg.resolve("svc.a")
        assert "Circular service dependency" in str(exc.value)
        assert exc.value.context["cycle"][0] == "svc.a"

    def test_interface_validation_success(self):
        reg = ServiceRegistry()
        reg.register("svc.i", dict, interface=dict)
        assert reg.resolve("svc.i") == {}

    def test_interface_validation_failure(self):
        reg = ServiceRegistry()
        reg.register("svc.i", list, interface=dict)
        with pytest.raises(ServiceValidationError) as exc:
            reg.resolve("svc.i")
        assert "expected dict" in str(exc.value)

    def test_singleton_factory_failure_cached(self):
        reg = ServiceRegistry()
        calls = []

        def bad():
            calls.append(1)
            raise ValueError("factory down")

        reg.register("svc.bad", bad)
        with pytest.raises(ServiceResolutionError) as exc:
            reg.resolve("svc.bad")
        assert exc.value.context["cause"] == "ValueError"
        # Second resolve does not re-run the factory.
        with pytest.raises(ServiceResolutionError):
            reg.resolve("svc.bad")
        assert len(calls) == 1
        assert reg.describe("svc.bad")["state"] == ServiceState.FAILED.value
        assert not reg.is_available("svc.bad")

    def test_transient_failure_does_not_poison_entry(self):
        reg = ServiceRegistry()
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise ValueError("first call fails")
            return {"ok": True}

        reg.register("svc.flaky", flaky, lifetime=ServiceLifetime.TRANSIENT)
        with pytest.raises(ServiceResolutionError):
            reg.resolve("svc.flaky")
        assert reg.resolve("svc.flaky") == {"ok": True}
        assert reg.is_available("svc.flaky")

    def test_concurrent_singleton_creation_single_instance(self):
        reg = ServiceRegistry()
        reg.register("svc.thread", dict)
        results = []

        def worker():
            results.append(reg.resolve("svc.thread"))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(results) == 8
        assert all(r is results[0] for r in results)


class TestAvailabilityAndHealth:
    def test_is_available(self):
        reg = ServiceRegistry()
        assert not reg.is_available("svc.x")
        reg.register("svc.x", dict)
        assert reg.is_available("svc.x")  # lazy -> available
        reg.resolve("svc.x")
        assert reg.is_available("svc.x")

    def test_describe_missing(self):
        reg = ServiceRegistry()
        with pytest.raises(ServiceNotFoundError):
            reg.describe("svc.nope")

    def test_missing_dependencies_query(self):
        reg = ServiceRegistry()
        reg.register("svc.a", dict)
        reg.register("svc.b", dict, depends_on=["svc.a", "svc.ghost"])
        assert reg.missing_dependencies("svc.b") == ("svc.ghost",)

    def test_health_and_stats(self):
        reg = ServiceRegistry()
        reg.register("svc.one", dict, owner="mod.a")
        reg.register("svc.two", list, owner="mod.b",
                     lifetime=ServiceLifetime.TRANSIENT)
        health = reg.health()
        assert set(health) == {"svc.one", "svc.two"}
        stats = reg.stats()
        assert stats["total"] == 2
        assert stats["by_lifetime"]["SINGLETON"] == 1
        assert stats["by_lifetime"]["TRANSIENT"] == 1
        assert stats["by_owner"] == {"mod.a": 1, "mod.b": 1}
        assert stats["registered"] == 2

    def test_names_by_owner(self):
        reg = ServiceRegistry()
        reg.register("svc.a1", dict, owner="mod.a")
        reg.register("svc.a2", dict, owner="mod.a")
        reg.register("svc.b1", dict, owner="mod.b")
        assert reg.names(owner="mod.a") == ("svc.a1", "svc.a2")
        assert len(reg.names()) == 3

    def test_metadata_redacted_in_describe(self):
        reg = ServiceRegistry()
        reg.register("svc.x", dict, metadata={"password": "leak", "tier": "a"})
        d = reg.describe("svc.x")
        assert d["metadata"]["password"] == "***REDACTED***"
        assert d["metadata"]["tier"] == "a"


class TestRemoval:
    def test_remove_disposes_and_unregisters(self):
        reg = ServiceRegistry()
        log = []
        reg.register("svc.x", lambda: Closeable(log))
        inst = reg.resolve("svc.x")
        desc = reg.remove("svc.x")
        assert desc["name"] == "svc.x"
        assert inst.closed == 1
        assert not reg.has("svc.x")
        with pytest.raises(ServiceNotFoundError):
            reg.resolve("svc.x")

    def test_remove_missing_raises(self):
        reg = ServiceRegistry()
        with pytest.raises(ServiceNotFoundError):
            reg.remove("svc.nope")

    def test_cleanup_failure_reported_but_entry_removed(self):
        reg = ServiceRegistry()
        reg.register("svc.x", lambda: Closeable(fail_close=True))
        reg.resolve("svc.x")
        with pytest.raises(ServiceError) as exc:
            reg.remove("svc.x")
        assert exc.value.code == "SERVICE_CLEANUP_FAILED"
        # Deterministic: registry is consistent even though removal raised.
        assert not reg.has("svc.x")
        assert exc.value.context["service"] == "svc.x"

    def test_remove_owner_only_touches_own_services(self):
        reg = ServiceRegistry()
        log = []
        reg.register("svc.a1", lambda: Closeable(log), owner="mod.a")
        reg.register("svc.a2", dict, owner="mod.a")
        reg.register("svc.b1", dict, owner="mod.b")
        reg.resolve("svc.a1")  # instantiate so cleanup has work to do
        removed, errors = reg.remove_owner("mod.a")
        assert removed == ("svc.a1", "svc.a2")
        assert errors == ()
        assert reg.names() == ("svc.b1",)
        assert log and log[0].closed == 1

    def test_remove_owner_collects_errors(self):
        reg = ServiceRegistry()
        reg.register("svc.a1", lambda: Closeable(fail_close=True), owner="mod.a")
        reg.resolve("svc.a1")
        removed, errors = reg.remove_owner("mod.a")
        assert removed == ()
        assert len(errors) == 1
        assert not reg.has("svc.a1")  # removed despite cleanup failure

    def test_remove_owner_raise_on_error(self):
        reg = ServiceRegistry()
        reg.register("svc.a1", lambda: Closeable(fail_close=True), owner="mod.a")
        reg.resolve("svc.a1")
        with pytest.raises(ServiceError):
            reg.remove_owner("mod.a", raise_on_error=True)

    def test_remove_disposes_scoped_instances_too(self):
        reg = ServiceRegistry()
        log = []
        reg.register(
            "svc.sc", lambda: Closeable(log), lifetime=ServiceLifetime.SCOPED,
            owner="mod.a",
        )
        reg.create_scope("module:x")
        inst = reg.resolve("svc.sc", scope="module:x")
        reg.remove("svc.sc")
        assert inst.closed == 1


class TestEvents:
    def test_registration_and_removal_events(self):
        bus = EventBus()
        reg = ServiceRegistry(events=bus)
        seen = []
        bus.subscribe("service.*", seen.append)
        reg.register("svc.x", dict, owner="mod.a")
        reg.remove("svc.x")
        topics = [e.topic for e in seen]
        assert "service.registered" in topics
        assert "service.removed" in topics
        assert seen[0].source == "mod.a"
