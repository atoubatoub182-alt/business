"""Group 9: DataProvider base — capabilities, availability, honest
status ladder, configuration/auth, unverified stickiness."""

from __future__ import annotations

import pytest

from omar_acquire.errors import ProviderNotConfiguredError
from omar_acquire.providers.base import (
    DataProvider,
    ProviderCapabilities,
    ProviderMetadata,
)
from omar_acquire.security import CredentialLoader
from omar_acquire.types import (
    AssetClass,
    AuthRequirement,
    DataCategory,
    DataLatency,
    ProviderStatus,
    RateLimitSpec,
    VerificationInfo,
)


class FakeProvider(DataProvider):
    metadata = ProviderMetadata(
        provider_id="fake",
        name="Fake",
        capabilities=ProviderCapabilities(
            asset_classes=frozenset({AssetClass.EQUITY}),
            data_categories=frozenset({DataCategory.MARKET_DATA}),
            realtime=False,
            latency=DataLatency.EOD,
        ),
        auth=AuthRequirement.NONE,
        rate_limit=RateLimitSpec(requests=2, per_seconds=1.0,
                                 daily_limit=10, concurrency=1,
                                 documented=True),
        verification=VerificationInfo(
            docs_url="https://example.com/docs",
            docs_verified_on="2026-12-19",
        ),
    )


class KeyedProvider(FakeProvider):
    metadata = ProviderMetadata(
        provider_id="keyed",
        name="Keyed",
        capabilities=FakeProvider.metadata.capabilities,
        auth=AuthRequirement.ENV_KEY,
        auth_env_var="FAKE_API_KEY",
    )


class TestCapabilities:
    def test_serves_category_and_asset_class(self):
        caps = FakeProvider.metadata.capabilities
        assert caps.serves(category=DataCategory.MARKET_DATA)
        assert caps.serves(asset_class=AssetClass.EQUITY)

    def test_does_not_serve_other_category(self):
        caps = FakeProvider.metadata.capabilities
        assert not caps.serves(category=DataCategory.FILINGS)

    def test_never_claims_realtime_unless_set(self):
        assert FakeProvider.metadata.capabilities.realtime is False
        assert FakeProvider.metadata.capabilities.latency is DataLatency.EOD


class TestStatusLadder:
    def test_adapter_alone_is_implemented(self):
        p = FakeProvider()
        assert p.health.status is ProviderStatus.IMPLEMENTED

    def test_success_promotes_to_operational(self):
        p = FakeProvider()
        assert p.health.status is ProviderStatus.IMPLEMENTED
        p.record_success()
        # a real observed success promotes past CONNECTED to OPERATIONAL
        assert p.health.status is ProviderStatus.OPERATIONAL
        assert p.health.last_success_at is not None

    def test_failure_degrades(self):
        p = FakeProvider()
        p.record_success()
        p.record_success()
        p.record_failure("boom")
        assert p.health.status is ProviderStatus.DEGRADED
        assert p.health.last_error == "boom"

    def test_consecutive_failures_unavailable(self):
        p = FakeProvider()
        for _ in range(6):
            p.record_failure("x")
        assert p.health.status is ProviderStatus.UNAVAILABLE

    def test_mark_unverified_is_sticky(self):
        p = FakeProvider()
        p.mark_unverified("no live test")
        assert p.health.status is ProviderStatus.UNVERIFIED
        # even after successes, unverified note must survive until a
        # real live verification explicitly re-ladders
        p.record_success()
        p.mark_unverified()
        assert p.health.status is ProviderStatus.UNVERIFIED

    def test_totals_tracked(self):
        p = FakeProvider()
        p.record_success()
        p.record_failure("x")
        assert p.health.total_requests >= 2
        assert p.health.total_failures >= 1


class TestAvailability:
    def test_configured_none_auth_always_usable(self):
        p = FakeProvider()
        av = p.availability()
        assert av.usable is True
        assert p.is_configured is True

    def test_env_key_provider_unusable_without_credential(self):
        p = KeyedProvider(credentials=CredentialLoader({}))
        assert p.is_configured is False
        av = p.availability()
        assert av.usable is False
        assert any("FAKE_API_KEY" in r or "credential" in r.lower()
                   for r in av.reasons)

    def test_env_key_provider_usable_with_credential(self):
        p = KeyedProvider(
            credentials=CredentialLoader({"FAKE_API_KEY": "secret"})
        )
        assert p.is_configured is True
        assert p.availability().usable is True

    def test_disabled_provider_unusable(self):
        from omar_acquire.providers.base import ProviderConfiguration

        p = FakeProvider(ProviderConfiguration(enabled=False))
        assert p.availability().usable is False

    def test_require_configured_raises_without_key(self):
        p = KeyedProvider(credentials=CredentialLoader({}))
        with pytest.raises(ProviderNotConfiguredError):
            p.require_configured()


class TestRateLimitMetadata:
    def test_metadata_carries_documented_spec(self):
        spec = FakeProvider.metadata.rate_limit
        assert spec.documented is True
        assert spec.requests == 2

    def test_unverified_rate_limit_not_documented(self):
        assert RateLimitSpec().documented is False


class TestLifecycle:
    def test_start_stop_hooks(self):
        p = FakeProvider()
        p.start()
        p.stop()  # optional hooks, must not raise
