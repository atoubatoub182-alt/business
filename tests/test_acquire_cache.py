"""Group 27: unified cache integration — DataCache reuse, namespace
isolation, TTL, cache-aware provider skipping."""

from __future__ import annotations

from acquire_utils import equity, make_acquire_engine, quote_request
from omar_acquire.orchestration import AcquisitionRequest
from omar_acquire.types import DataCategory


class TestCacheIntegration:
    def test_data_cache_service_reused(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            cache = engine.get_service("data.cache")
            assert cache is not None
            # engine wired the same instance
            assert acq.engine._cache is cache
        finally:
            engine.stop()

    def test_cache_hit_skips_provider(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            p = acq.registry.get("mock")
            acq.engine.run([quote_request(inst, force=False)])
            calls = len(p.calls)
            acq.engine.run([quote_request(inst, force=False)])
            assert len(p.calls) == calls
            m = acq.metrics()
            assert m["cache"]["hits"] >= 1
        finally:
            engine.stop()

    def test_cache_namespace_isolated(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            cache = engine.get_service("data.cache")
            cache.put("shared-key", ["acq"], namespace="acquisition")
            # another namespace must not see it
            assert cache.get("shared-key", namespace="other.ns") is None
            assert cache.get(
                "shared-key", namespace="acquisition"
            ) == ["acq"]
        finally:
            engine.stop()

    def test_cache_ttl_expiry(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            cache = engine.get_service("data.cache")
            cache.put("temp", 1, namespace="acquisition",
                      ttl_seconds=0.001)
            import time

            time.sleep(0.01)
            # expired entries read as miss (backend semantics)
            val = cache.get("temp", namespace="acquisition")
            assert val is None
        finally:
            engine.stop()

    def test_news_cache_ttl_differs_from_market(self, tmp_path):
        """Per-category TTLs: market data short, macro long."""
        from omar_acquire.orchestration import _CACHE_TTL

        assert _CACHE_TTL[DataCategory.MARKET_DATA] < (
            _CACHE_TTL[DataCategory.MACRO]
        )

    def test_records_cached_are_json_safe(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            acq.engine.run([quote_request(inst, force=True)])
            cache = engine.get_service("data.cache")
            # retrieve any acquisition entry without serialization crash
            val = cache.get(
                acq.engine._cache_key(
                    quote_request(inst, force=True)
                ),
                namespace="acquisition",
            )
            assert isinstance(val, list) and val
            assert "price" in val[0] or "close" in val[0]
        finally:
            engine.stop()
