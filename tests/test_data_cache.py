"""Groups 12+13: Cache integration (reuses omar_ai ResponseCache) and
cache isolation — namespaces, TTL, invalidation, stampede, policies."""

from __future__ import annotations

import threading
import time

import pytest

from omar_ai.cache import CachePolicy, ResponseCache
from omar_data import (
    AiCacheBackend,
    BackendUnavailableError,
    DataCache,
    MemoryCacheBackend,
    NamespaceError,
    RedisCacheBackend,
)
from omar_data.cache import CacheBackend


class FakeClock:
    def __init__(self) -> None:
        self.t = 1_000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def make_cache(clock: FakeClock | None = None, **policy_kw) -> DataCache:
    policy = CachePolicy(**policy_kw)
    inner = ResponseCache(policy, clock=clock or time.time)
    return DataCache(AiCacheBackend(inner))


class TestUnifiedInterface:
    def test_put_get_roundtrip(self):
        c = make_cache()
        assert c.put("k", {"v": 1}, namespace="finance") is True
        assert c.get("k", namespace="finance") == {"v": 1}

    def test_miss_returns_none(self):
        c = make_cache()
        assert c.get("nope", namespace="finance") is None

    def test_invalidate(self):
        c = make_cache()
        c.put("k", "v", namespace="finance")
        assert c.invalidate("k", namespace="finance") is True
        assert c.get("k", namespace="finance") is None
        assert c.invalidate("k", namespace="finance") is False

    def test_clear(self):
        c = make_cache()
        for i in range(5):
            c.put(f"k{i}", i, namespace="finance")
        assert c.clear() == 5
        assert c.get("k0", namespace="finance") is None

    def test_snapshot_counters(self):
        c = make_cache()
        c.put("k", "v", namespace="finance")
        c.get("k", namespace="finance")
        c.get("miss", namespace="finance")
        snap = c.snapshot()
        assert snap["backend"] == "ai-shared"
        assert snap["stores"] >= 1
        assert snap["hits"] >= 1
        assert snap["misses"] >= 1
        assert 0.0 <= snap["hit_rate"] <= 1.0

    def test_make_key_deterministic_and_version_aware(self):
        k1 = DataCache.make_key(namespace="finance", key="q", version="1")
        k2 = DataCache.make_key(namespace="finance", key="q", version="1")
        k3 = DataCache.make_key(namespace="finance", key="q", version="2")
        assert k1 == k2
        assert k1 != k3
        # different namespace -> different key material
        k4 = DataCache.make_key(namespace="ops", key="q", version="1")
        assert k1 != k4

    def test_make_key_validates_inputs(self):
        with pytest.raises(NamespaceError):
            DataCache.make_key(namespace="BAD NS", key="q")
        with pytest.raises(Exception):
            DataCache.make_key(namespace="finance", key="")

    def test_backend_is_the_ai_cache_not_a_second_implementation(self):
        """Data layer REUSES omar_ai's ResponseCache (one cache)."""
        c = make_cache()
        assert isinstance(c.backend, AiCacheBackend)
        assert isinstance(c.backend.inner, ResponseCache)

    def test_memory_backend_is_same_class(self):
        b = MemoryCacheBackend()
        assert isinstance(b.inner, ResponseCache)
        assert b.backend_name == "memory"


class TestTtlAndInvalidation:
    def test_ttl_expiry(self):
        clock = FakeClock()
        c = make_cache(clock=clock, default_ttl_seconds=60)
        c.put("k", "v", namespace="finance")
        assert c.get("k", namespace="finance") == "v"
        clock.advance(59)
        assert c.get("k", namespace="finance") == "v"
        clock.advance(2)
        assert c.get("k", namespace="finance") is None

    def test_per_entry_ttl_overrides_default(self):
        clock = FakeClock()
        c = make_cache(clock=clock, default_ttl_seconds=600)
        c.put("short", "v", namespace="finance", ttl_seconds=10)
        clock.advance(11)
        assert c.get("short", namespace="finance") is None

    def test_ttl_zero_expires_immediately(self):
        clock = FakeClock()
        c = make_cache(clock=clock)
        c.put("k", "v", namespace="finance", ttl_seconds=0)
        clock.advance(0.5)
        assert c.get("k", namespace="finance") is None

    def test_lru_eviction_bound(self):
        c = make_cache(max_entries=10)
        for i in range(15):
            c.put(f"k{i}", i, namespace="finance")
        snap = c.snapshot()
        assert snap["size"] <= 10
        assert snap["evictions"] >= 5
        # oldest evicted, newest present
        assert c.get("k14", namespace="finance") == 14
        assert c.get("k0", namespace="finance") is None

    def test_oversized_entry_rejected(self):
        c = make_cache(max_entry_bytes=100)
        ok = c.put("k", "x" * 500, namespace="finance")
        assert ok is False
        assert c.get("k", namespace="finance") is None

    def test_disabled_cache_stores_nothing(self):
        c = make_cache(enabled=False)
        assert c.put("k", "v", namespace="finance") is False
        assert c.get("k", namespace="finance") is None

    def test_invalidate_where_pattern(self):
        """Version-busting: remove entries by key material predicate."""
        inner = ResponseCache(CachePolicy())
        c = DataCache(AiCacheBackend(inner))
        k_old = DataCache.make_key(
            namespace="finance", key="report", version="1"
        )
        k_new = DataCache.make_key(
            namespace="finance", key="report", version="2"
        )
        c.put(k_old, "old", namespace="finance")
        c.put(k_new, "new", namespace="finance")
        # stored keys are namespace-composed — match on the composition
        skey_old = DataCache.storage_key("finance", k_old)
        removed = inner.invalidate_where(lambda k: k == skey_old)
        assert removed == 1
        assert c.get(k_old, namespace="finance") is None
        assert c.get(k_new, namespace="finance") == "new"


class TestCacheIsolation:
    def test_namespaces_never_collide(self):
        c = make_cache()
        c.put("shared-key", "finance-value", namespace="finance")
        c.put("shared-key", "ops-value", namespace="ops")
        assert c.get("shared-key", namespace="finance") == "finance-value"
        assert c.get("shared-key", namespace="ops") == "ops-value"

    def test_cross_namespace_invalidate_is_noop(self):
        c = make_cache()
        c.put("k", "v", namespace="finance")
        # wrong namespace cannot invalidate another's entry
        assert c.invalidate("k", namespace="ops") is False
        assert c.get("k", namespace="finance") == "v"

    def test_namespace_validation_on_every_op(self):
        c = make_cache()
        with pytest.raises(NamespaceError):
            c.get("k", namespace="not valid")
        with pytest.raises(NamespaceError):
            c.put("k", "v", namespace="..")
        with pytest.raises(NamespaceError):
            c.invalidate("k", namespace="UPPER")

    def test_sensitive_namespace_never_cached(self):
        policy = CachePolicy(sensitive_prefixes=("user",))
        inner = ResponseCache(policy)
        c = DataCache(AiCacheBackend(inner))
        assert c.put("k", "secret", namespace="user.private") is False
        assert c.get("k", namespace="user.private") is None
        snap = c.snapshot()
        assert snap["bypassed_sensitive"] >= 1

    def test_sensitive_suffix_namespace_bypass(self):
        """Namespaces carrying the ':sensitive' marker (as produced by
        the AI ContextManager) are never cached by the shared engine,
        even without explicit policy prefixes. Verified at the backend
        level because DataCache's own namespace grammar is stricter.
        """
        inner = ResponseCache(CachePolicy())
        backend = AiCacheBackend(inner)
        ns = "user:abc:sensitive"
        assert backend.put("k", "secret", namespace=ns) is False
        assert backend.get("k", namespace=ns) is None
        assert backend.stats()["bypassed_sensitive"] >= 1

    def test_clear_only_affects_this_cache_instance(self):
        other_inner = ResponseCache(CachePolicy())
        other = DataCache(AiCacheBackend(other_inner))
        other.put("k", "other", namespace="finance")
        c = make_cache()
        c.put("k", "mine", namespace="finance")
        c.clear()
        assert c.get("k", namespace="finance") is None
        assert other.get("k", namespace="finance") == "other"


class TestStampedeProtection:
    def test_single_flight_one_loader_call(self):
        c = make_cache()
        calls = {"n": 0}
        barrier = threading.Barrier(8)

        def loader() -> str:
            calls["n"] += 1
            time.sleep(0.05)
            return "computed"

        results: list[str] = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def worker() -> None:
            try:
                barrier.wait(timeout=5)
                v = c.get_or_load(
                    "hot", loader, namespace="finance"
                )
                with lock:
                    results.append(v)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, errors[:3]
        assert results == ["computed"] * 8
        assert calls["n"] == 1  # exactly one loader invocation

    def test_loader_failure_not_cached_and_retryable(self):
        c = make_cache()
        attempts = {"n": 0}

        def failing() -> str:
            attempts["n"] += 1
            raise RuntimeError("backend down")

        with pytest.raises(RuntimeError):
            c.get_or_load("k", failing, namespace="finance")
        assert attempts["n"] == 1
        # failure was not cached — second attempt runs the loader again
        with pytest.raises(RuntimeError):
            c.get_or_load("k", failing, namespace="finance")
        assert attempts["n"] == 2
        assert c.get("k", namespace="finance") is None

    def test_get_or_load_returns_cached_without_loader(self):
        c = make_cache()
        c.put("k", "cached", namespace="finance")

        def loader() -> str:
            raise AssertionError("loader must not run on cache hit")

        assert c.get_or_load("k", loader, namespace="finance") == "cached"

    def test_stampede_waits_counted(self):
        c = make_cache()
        barrier = threading.Barrier(4)

        def loader() -> str:
            time.sleep(0.05)
            return "v"

        def worker() -> None:
            barrier.wait(timeout=5)
            c.get_or_load("k", loader, namespace="finance")

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert c.snapshot()["stampede_waits"] >= 1


class TestBackends:
    def test_redis_backend_refuses_by_design(self):
        with pytest.raises(BackendUnavailableError) as exc:
            RedisCacheBackend("redis://localhost:6379/0")
        assert exc.value.code == "BACKEND_UNAVAILABLE"
        assert "NOT implemented" in str(exc.value)

    def test_ai_backend_wraps_shared_instance(self):
        inner = ResponseCache(CachePolicy())
        b = AiCacheBackend(inner)
        assert b.inner is inner
        assert b.backend_name == "ai-shared"

    def test_backend_contract_is_abstract(self):
        assert isinstance(make_cache().backend, CacheBackend)
        # RedisCacheBackend cannot even be constructed (by design),
        # so the contract check runs against the working backends.
