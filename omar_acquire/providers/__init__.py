"""Provider ecosystem: ABC, registry, factory, built-in connectors."""

from __future__ import annotations

from .base import (
    DataProvider,
    ProviderCapabilities,
    ProviderConfiguration,
    ProviderLifecycle,
    ProviderMetadata,
    classify_http_status,
    normalize_provider_error,
)
from .factory import ProviderFactory
from .registry import ProviderRegistry

# built-in connectors (import registers their classes)
from .coingecko import CoinGeckoProvider          # noqa: E402
from .ecb import EcbProvider                      # noqa: E402
from .frankfurter import FrankfurterProvider      # noqa: E402
from .rss_news import RssNewsProvider             # noqa: E402
from .sec_edgar import SecEdgarProvider           # noqa: E402
from .worldbank import WorldBankProvider          # noqa: E402
from .mock import FailingProvider, MockProvider, RateLimitedProvider  # noqa: E402

for _cls in (
    FrankfurterProvider,
    CoinGeckoProvider,
    WorldBankProvider,
    SecEdgarProvider,
    EcbProvider,
    RssNewsProvider,
    MockProvider,
    FailingProvider,
    RateLimitedProvider,
):
    ProviderFactory.register(_cls.metadata.provider_id, _cls)

#: connectors evaluated and NOT implemented (documented rejections)
REJECTED_PROVIDERS: dict[str, str] = {
    "stooq": (
        "terms restrict to personal use, no redistribution; scripted "
        "CSV access reported refused (CAPTCHA/proof-of-work, Oct 2026) "
        "— violates mission rule against bypassing access restrictions"
    ),
    "yahoo_finance": (
        "no official public API; programmatic access violates Yahoo "
        "ToS (scraping) — not implemented"
    ),
    "fred": (
        "requires account-issued API key (registration) — documented "
        "as future optional-key integration, not implemented"
    ),
    "alpha_vantage": "requires free-tier API key registration — not implemented",
    "twelve_data": "requires API key registration — not implemented",
    "newsapi": "requires API key registration — not implemented",
}

__all__ = [
    "DataProvider",
    "ProviderCapabilities",
    "ProviderConfiguration",
    "ProviderLifecycle",
    "ProviderMetadata",
    "ProviderRegistry",
    "ProviderFactory",
    "classify_http_status",
    "normalize_provider_error",
    "FrankfurterProvider",
    "CoinGeckoProvider",
    "WorldBankProvider",
    "SecEdgarProvider",
    "EcbProvider",
    "RssNewsProvider",
    "MockProvider",
    "FailingProvider",
    "RateLimitedProvider",
    "REJECTED_PROVIDERS",
]
