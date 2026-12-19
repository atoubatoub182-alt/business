"""ProviderFactory — built-in connector classes + registration hook.

``ProviderFactory.create`` instantiates a configured provider from its
id. Third-party connectors register their class once; nothing in the
core needs rewriting to add a provider.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Type

from ..errors import ProviderNotFoundError, RequestValidationError
from ..http import SafeHttpClient, Transport, UrllibTransport
from ..security import CredentialLoader
from .base import DataProvider, ProviderConfiguration

ProviderBuilder = Callable[
    [ProviderConfiguration, SafeHttpClient, CredentialLoader], DataProvider
]


class ProviderFactory:
    _builders: dict[str, ProviderBuilder] = {}
    _classes: dict[str, Type[DataProvider]] = {}

    @classmethod
    def register(
        cls, provider_id: str, klass: Type[DataProvider]
    ) -> None:
        cls._classes[provider_id] = klass

    @classmethod
    def register_builder(
        cls, provider_id: str, builder: ProviderBuilder
    ) -> None:
        cls._builders[provider_id] = builder

    @classmethod
    def known_ids(cls) -> list[str]:
        return sorted(set(cls._classes) | set(cls._builders))

    @classmethod
    def create(
        cls,
        provider_id: str,
        config: ProviderConfiguration | None = None,
        *,
        transport: Transport | None = None,
        credentials: CredentialLoader | None = None,
        http: SafeHttpClient | None = None,
    ) -> DataProvider:
        config = config or ProviderConfiguration()
        credentials = credentials or CredentialLoader()
        if provider_id in cls._builders:
            if http is None:
                raise RequestValidationError(
                    "builder-based provider requires an http client",
                    context={"provider_id": provider_id},
                )
            return cls._builders[provider_id](config, http, credentials)
        klass = cls._classes.get(provider_id)
        if klass is None:
            raise ProviderNotFoundError(
                "no built-in provider class for id",
                context={"provider_id": provider_id,
                         "known": cls.known_ids()},
            )
        if http is None:
            transport = transport or UrllibTransport()
            meta = klass.metadata
            http = SafeHttpClient(
                transport=transport,
                base_url=config.base_url or "",
                timeout=config.timeout,
                max_bytes=config.max_bytes,
                default_headers=dict(config.extra_headers),
            )
            _ = meta
        return klass(config, http=http, credentials=credentials)


def _register_builtin(
    provider_id: str, klass: Type[DataProvider]
) -> None:
    ProviderFactory.register(provider_id, klass)


__all__ = ["ProviderFactory", "_register_builtin"]
