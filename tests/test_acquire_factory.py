"""Group 11: provider factory — create by id, builders, config,
honest error for unknown ids."""

from __future__ import annotations

import pytest

from omar_acquire.errors import ProviderNotFoundError
from omar_acquire.providers import (
    MockProvider,
    ProviderFactory,
    ProviderRegistry,
)
from omar_acquire.providers.base import ProviderConfiguration


class TestCreate:
    def test_create_mock_by_id(self):
        p = ProviderFactory.create("mock")
        assert isinstance(p, MockProvider)
        assert p.provider_id == "mock"

    def test_create_with_configuration(self):
        conf = ProviderConfiguration(enabled=True, timeout=3.0)
        p = ProviderFactory.create("mock", conf)
        assert p.config.timeout == 3.0

    def test_unknown_id_raises_with_known(self):
        with pytest.raises(ProviderNotFoundError) as ei:
            ProviderFactory.create("nope")
        ctx = ei.value.context or {}
        known = ctx.get("known", [])
        assert "mock" in known

    def test_known_ids_lists_builtins(self):
        ids = ProviderFactory.known_ids()
        for expected in (
            "mock", "frankfurter", "coingecko", "worldbank",
            "sec_edgar", "ecb", "rss_news",
        ):
            assert expected in ids

    def test_registry_populated_from_factory_classes(self):
        # importing providers registers classes with the factory
        assert "mock" in ProviderFactory.known_ids()


class TestBuilders:
    def test_register_and_use_builder(self):
        conf = ProviderConfiguration()
        created = {}

        def builder(cfg, http, credentials):
            created["cfg"] = cfg
            return MockProvider(cfg, http=http, credentials=credentials)

        ProviderFactory.register_builder("builder-test", builder)
        try:
            from omar_acquire.http import MockTransport, SafeHttpClient

            p = ProviderFactory.create(
                "builder-test",
                conf,
                http=SafeHttpClient(transport=MockTransport()),
            )
            assert isinstance(p, MockProvider)
            assert created["cfg"] is conf
        finally:
            ProviderFactory._builders.pop("builder-test", None)

    def test_builder_without_http_raises(self):
        ProviderFactory.register_builder(
            "builder-nohttp",
            lambda cfg, http, credentials: MockProvider(cfg),
        )
        try:
            with pytest.raises(Exception):
                ProviderFactory.create("builder-nohttp")
        finally:
            ProviderFactory._builders.pop("builder-nohttp", None)


class TestRegistryFactoryFlow:
    def test_create_then_register_then_discover(self):
        reg = ProviderRegistry()
        p = ProviderFactory.create("mock")
        reg.register(p)
        assert any(
            x.provider_id == "mock"
            for x in reg.discover()
        )
