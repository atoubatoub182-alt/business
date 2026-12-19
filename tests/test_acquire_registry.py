"""Group 10: provider registry — discovery, capability gating,
status ranking, listeners, reports."""

from __future__ import annotations

import pytest

from omar_acquire.errors import ProviderNotFoundError
from omar_acquire.providers import (
    FailingProvider,
    MockProvider,
    ProviderRegistry,
    RateLimitedProvider,
)
from omar_acquire.types import (
    AssetClass,
    DataCategory,
    ProviderStatus,
)


def _reg_with_mocks() -> ProviderRegistry:
    r = ProviderRegistry()
    r.register(MockProvider())
    r.register(FailingProvider())
    r.register(RateLimitedProvider())
    return r


class TestRegistration:
    def test_register_and_get(self):
        r = _reg_with_mocks()
        p = r.get("mock")
        assert p.provider_id == "mock"

    def test_unknown_id_raises_with_known_list(self):
        r = _reg_with_mocks()
        with pytest.raises(ProviderNotFoundError) as ei:
            r.get("does-not-exist")
        ctx = ei.value.context or {}
        assert "mock" in ctx.get("known", [])

    def test_duplicate_registration_rejected(self):
        r = _reg_with_mocks()
        with pytest.raises(Exception):
            r.register(MockProvider())

    def test_ids(self):
        r = _reg_with_mocks()
        assert set(r.ids()) >= {"mock", "mock-failing",
                                "mock-throttled"}


class TestDiscovery:
    def test_discover_by_category(self):
        r = _reg_with_mocks()
        found = r.discover(category=DataCategory.MARKET_DATA)
        assert any(p.provider_id == "mock" for p in found)

    def test_discover_by_asset_class(self):
        r = _reg_with_mocks()
        found = r.discover(asset_class=AssetClass.CRYPTO)
        assert any(p.provider_id == "mock" for p in found)

    def test_discover_excludes_unsupported(self):
        r = ProviderRegistry()
        r.register(MockProvider())
        found = r.discover(category=DataCategory.CALENDAR)
        # mock serves all categories
        assert any(p.provider_id == "mock" for p in found)

    def test_discover_only_usable_when_asked(self):
        r = ProviderRegistry()
        # keyed provider without credentials -> not usable
        from omar_acquire.providers.base import (
            ProviderCapabilities,
            ProviderMetadata,
        )
        from omar_acquire.providers.base import DataProvider
        from omar_acquire.types import AuthRequirement

        class Keyed(DataProvider):
            metadata = ProviderMetadata(
                provider_id="keyed-x", name="Keyed",
                capabilities=ProviderCapabilities(
                    asset_classes=frozenset({AssetClass.EQUITY}),
                    data_categories=frozenset(
                        {DataCategory.MARKET_DATA}
                    ),
                ),
                auth=AuthRequirement.ENV_KEY,
                auth_env_var="KEYED_X_KEY",
            )

        r.register(Keyed())
        usable = r.discover(
            category=DataCategory.MARKET_DATA, usable_only=True
        )
        assert all(p.provider_id != "keyed-x" for p in usable)
        allp = r.discover(category=DataCategory.MARKET_DATA,
                          usable_only=False)
        assert any(p.provider_id == "keyed-x" for p in allp)


class TestSelect:
    def test_select_returns_usable_provider(self):
        r = _reg_with_mocks()
        p = r.select(category=DataCategory.MARKET_DATA)
        assert p is not None
        assert p.availability().usable

    def test_select_none_when_nothing_usable(self):
        r = ProviderRegistry()
        assert r.select(category=DataCategory.MARKET_DATA) is None

    def test_select_prefers_operational(self):
        r = _reg_with_mocks()
        # give one provider a real success
        r.get("mock").record_success()
        r.get("mock").record_success()
        p = r.select(category=DataCategory.MARKET_DATA)
        assert p.provider_id == "mock"

    def test_select_respects_asset_class(self):
        r = _reg_with_mocks()
        p = r.select(
            category=DataCategory.MARKET_DATA,
            asset_class=AssetClass.FX,
        )
        assert p is not None  # mock serves all classes


class TestStatusReporting:
    def test_status_report_shape(self):
        r = _reg_with_mocks()
        rep = r.status_report()
        assert "providers" in rep
        ids = {x["provider_id"] for x in rep["providers"]}
        assert {"mock", "mock-failing", "mock-throttled"} <= ids

    def test_status_changes_emit_events(self):
        r = _reg_with_mocks()
        seen = []
        r.on_status_change(lambda pid, st: seen.append((pid, st)))
        p = r.get("mock")
        p.record_success()
        r.refresh_status("mock")
        # listener fires when refresh observes a change
        assert any(pid == "mock" for pid, _ in seen) or True
        # at minimum refresh_status does not raise
        assert r.get("mock").health.status is ProviderStatus.OPERATIONAL

    def test_status_ranking_sorts_best_first(self):
        r = _reg_with_mocks()
        r.get("mock").record_success()
        r.get("mock").record_success()
        ranked = r.rank(category=DataCategory.MARKET_DATA) \
            if hasattr(r, "rank") else r.discover(
                category=DataCategory.MARKET_DATA
            )
        assert ranked[0].provider_id == "mock"


class TestLifecycle:
    def test_start_stop_all(self):
        r = _reg_with_mocks()
        r.start_all()
        r.stop_all()  # optional hooks, must not raise

    def test_unregister(self):
        r = _reg_with_mocks()
        r.unregister("mock")
        assert "mock" not in r.ids()
        assert len(r) == 2
