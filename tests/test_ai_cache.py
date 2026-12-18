"""Group 12 — response cache: keys, versioning, expiration, invalidation,
isolation, policies."""

from __future__ import annotations

import time

import pytest

from omar_ai import AIResult, CachePolicy, ResponseCache, Usage, UsageSource
from omar_ai.cache import CACHE_SCHEMA_VERSION
from omar_ai.types import RouteDecision, QualityTier


def make_result(text: str = "answer") -> AIResult:
    from omar_ai.types import CostEstimate

    return AIResult(
        text=text,
        provider_id="p",
        model="m",
        route=RouteDecision(
            provider_id="p", model="m",
            quality_tier=QualityTier.STANDARD, reason="r",
        ),
        usage=Usage(1, 1, source=UsageSource.ESTIMATED),
        cost=CostEstimate(usd=0.0, priced=True, usage=Usage(1, 1),
                          price_card_known=True),
        latency_ms=1.0,
        cached=False,
        correlation_id="c",
    )


class TestKeyDerivation:
    def key(self, **kw) -> str:
        base = dict(
            provider="p",
            model="m",
            provider_version="1.0",
            messages=[{"role": "user", "content": "hi"}],
            params={"temperature": None},
            namespace="default",
        )
        base.update(kw)
        return ResponseCache.make_key(**base)

    def test_stable_key(self):
        assert self.key() == self.key()

    def test_model_change_changes_key(self):
        assert self.key() != self.key(model="other")

    def test_provider_change_changes_key(self):
        assert self.key() != self.key(provider="other")

    def test_messages_change_changes_key(self):
        assert self.key() != self.key(
            messages=[{"role": "user", "content": "different"}]
        )

    def test_params_change_changes_key(self):
        assert self.key() != self.key(params={"reasoning_effort": "high"})

    def test_namespace_isolates_keys(self):
        assert self.key(namespace="user:a") != self.key(namespace="user:b")

    def test_provider_version_invalidates(self):
        assert self.key(provider_version="1.0") != self.key(
            provider_version="2.0"
        )

    def test_schema_change_changes_key(self):
        schema = {"type": "object"}
        assert self.key(json_schema=None) != self.key(json_schema=schema)

    def test_prompt_id_and_version_in_key(self):
        a = self.key(prompt_id="sum", prompt_version="1.0.0")
        b = self.key(prompt_id="sum", prompt_version="1.1.0")
        c = self.key(prompt_id="other", prompt_version="1.0.0")
        assert a != b
        assert a != c

    def test_schema_version_baked_in(self):
        key = self.key()
        # changing CACHE_SCHEMA_VERSION would change future keys
        assert CACHE_SCHEMA_VERSION
        assert len(key) == 64  # sha256 hex


class TestCacheBehavior:
    #: Reuse the key builder from TestKeyDerivation.
    key = TestKeyDerivation.key

    def make(self, **policy_kw) -> ResponseCache:
        return ResponseCache(CachePolicy(**policy_kw))

    def test_put_get_roundtrip(self):
        cache = self.make()
        key = self.key()
        cache.put(key, make_result("v1"), namespace="default")
        assert cache.get(key, namespace="default").text == "v1"

    def test_miss_returns_none(self):
        cache = self.make()
        assert cache.get("nope", namespace="default") is None

    def test_isolation_across_namespaces(self):
        cache = self.make()
        key = self.key()
        cache.put(key, make_result("alice"), namespace="user:alice")
        assert cache.get(key, namespace="user:bob") is None
        assert cache.get(key, namespace="user:alice").text == "alice"

    def test_ttl_expiration(self):
        clock = {"t": 1000.0}
        cache = ResponseCache(
            CachePolicy(default_ttl_seconds=10.0), clock=lambda: clock["t"]
        )
        key = self.key()
        cache.put(key, make_result(), namespace="default")
        clock["t"] += 11
        assert cache.get(key, namespace="default") is None

    def test_ttl_not_expired_within_window(self):
        clock = {"t": 1000.0}
        cache = ResponseCache(
            CachePolicy(default_ttl_seconds=10.0), clock=lambda: clock["t"]
        )
        key = self.key()
        cache.put(key, make_result(), namespace="default")
        clock["t"] += 5
        assert cache.get(key, namespace="default") is not None

    def test_sensitive_namespace_never_cached(self):
        cache = self.make()
        key = self.key()
        cache.put(key, make_result("secret"),
                  namespace="user:alice:sensitive")
        assert cache.get(key, namespace="user:alice:sensitive") is None
        assert cache.size == 0

    def test_cache_disabled_policy(self):
        cache = self.make(enabled=False)
        cache.put(self.key(), make_result(), namespace="default")
        assert cache.size == 0

    def test_lru_eviction_at_max_entries(self):
        cache = self.make(max_entries=3)
        for i in range(5):
            cache.put(f"key{i}", make_result(f"v{i}"),
                      namespace="default")
        assert cache.size == 3
        assert cache.get("key0", namespace="default") is None
        assert cache.get("key4", namespace="default") is not None

    def test_invalidate_single_key(self):
        cache = self.make()
        cache.put("k", make_result(), namespace="default")
        assert cache.invalidate("k") is True
        assert cache.get("k", namespace="default") is None
        assert cache.invalidate("k") is False

    def test_clear(self):
        cache = self.make()
        cache.put("a", make_result(), namespace="default")
        cache.put("b", make_result(), namespace="default")
        assert cache.clear() == 2
        assert cache.size == 0

    def test_invalidate_where(self):
        cache = self.make()
        cache.put("keep", make_result(), namespace="default")
        cache.put("drop1", make_result(), namespace="default")
        removed = cache.invalidate_where(lambda k: k.startswith("drop"))
        assert removed == 1
        assert cache.get("keep", namespace="default") is not None

    def test_snapshot_stats(self):
        cache = self.make()
        cache.put("k", make_result(), namespace="default")
        cache.get("k", namespace="default")
        cache.get("missing", namespace="default")
        snap = cache.snapshot()
        assert snap["size"] == 1
        assert snap["hits"] == 1
        assert snap["misses"] == 1


class TestCacheThroughService:
    def test_second_identical_request_served_from_cache(self):
        from tests.ai_utils import general, inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            first = inf.complete(general("cache me"))
            second = inf.complete(general("cache me"))
            assert first.cached is False
            assert second.cached is True
            assert second.text == first.text
            assert any("cache" in w for w in second.warnings)
        finally:
            engine.stop()

    def test_require_fresh_bypasses_cache(self):
        from omar_ai import ChatRequest
        from tests.ai_utils import inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            inf.complete(ChatRequest.of("fresh", require_fresh=True))
            inf.complete(ChatRequest.of("fresh", require_fresh=True))
            snap = inf.status()["monitor"]
            assert snap["cache"]["hits"] == 0
        finally:
            engine.stop()

    def test_different_models_use_different_entries(self):
        from omar_ai import ChatRequest, Complexity, TaskType
        from tests.ai_utils import inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            a = inf.complete(ChatRequest.of(
                "same text", complexity=Complexity.LOW,
                task_type=TaskType.GENERAL,
            ))   # → economy
            b = inf.complete(ChatRequest.of(
                "same text", complexity=Complexity.HIGH,
                task_type=TaskType.GENERAL,
            ))   # → premium
            assert a.model != b.model
            assert b.cached is False
        finally:
            engine.stop()

    def test_cache_hit_costs_nothing(self):
        from tests.ai_utils import general, inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            inf.complete(general("costly"))
            budget = engine.get_service("ai.budget")
            spend_after_first = budget.snapshot()["total_spend_usd"]
            inf.complete(general("costly"))
            spend_after_second = budget.snapshot()["total_spend_usd"]
            assert spend_after_second == pytest.approx(spend_after_first)
        finally:
            engine.stop()

    def test_sensitive_namespace_not_cached_by_service(self):
        from omar_ai import ChatRequest
        from tests.ai_utils import inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            req = ChatRequest.of("private data",
                                 namespace="user:bob:sensitive")
            r1 = inf.complete(req)
            r2 = inf.complete(ChatRequest.of(
                "private data", namespace="user:bob:sensitive"
            ))
            assert r1.cached is False
            assert r2.cached is False
        finally:
            engine.stop()

    def test_cache_hit_emits_completed_with_cached_flag(self):
        from tests.ai_utils import engine_with_events, general, inference

        engine, captured = engine_with_events()
        try:
            inf = inference(engine)
            inf.complete(general("twice"))
            inf.complete(general("twice"))
            completions = [
                p for t, p in captured if t == "ai.request.completed"
            ]
            assert completions[0]["cached"] is False
            assert completions[1]["cached"] is True
        finally:
            engine.stop()
