"""Group 14: CoinGecko connector — recorded fixtures, optional API key
header, provider slug mapping, market-chart series.

Free-tier rate limits and terms are NOT asserted here: they were not
verified against official docs, so no numbers are invented.
"""

from __future__ import annotations

import json

import pytest

from omar_acquire.errors import ProviderHttpError
from omar_acquire.http import HttpResponse, MockTransport, SafeHttpClient
from omar_acquire.instruments import Instrument
from omar_acquire.providers import CoinGeckoProvider
from omar_acquire.security import CredentialLoader
from omar_acquire.types import AuthRequirement, DataCategory, DataLatency

BTC = Instrument.create(
    "BTC", "crypto", quote_currency="USD",
    provider_symbols={"coingecko": "bitcoin"},
)


def _client(routes: dict[str, object]) -> SafeHttpClient:
    t = MockTransport()
    for prefix, payload in routes.items():
        body = payload if isinstance(payload, bytes) else json.dumps(
            payload
        ).encode()
        t.add(prefix, HttpResponse(
            status=200,
            headers={"content-type": "application/json"},
            body=body, url=prefix,
        ))
    return SafeHttpClient(transport=t)


class TestMetadataHonesty:
    def test_auth_is_optional_env_key(self):
        assert CoinGeckoProvider.metadata.auth is AuthRequirement.ENV_KEY
        assert CoinGeckoProvider.metadata.auth_env_var == "COINGECKO_API_KEY"

    def test_never_claims_realtime(self):
        caps = CoinGeckoProvider.metadata.capabilities
        assert caps.realtime is False

    def test_no_invented_rate_limits(self):
        spec = CoinGeckoProvider.metadata.rate_limit
        # unverified free-tier numbers must not be documented as fact
        assert spec.documented is False

    def test_serves_crypto_market_data(self):
        caps = CoinGeckoProvider.metadata.capabilities
        assert caps.serves(category=DataCategory.MARKET_DATA)
        assert caps.serves(asset_class="crypto")


class TestMarkets:
    def _provider(self, key: str | None = None) -> CoinGeckoProvider:
        creds = CredentialLoader(
            {"COINGECKO_API_KEY": key} if key else {}
        )
        return CoinGeckoProvider(
            http=_client({
                "https://api.coingecko.com/api/v3/coins/markets": [
                    {"id": "bitcoin", "symbol": "btc",
                     "name": "Bitcoin", "current_price": 95000.25,
                     "last_updated": "2026-12-19T10:00:00.000Z",
                     "vs_currency": "usd"},
                ],
                "https://api.coingecko.com/api/v3/coins/bitcoin/"
                "market_chart": {
                    "prices": [
                        [1766131200000, 94000.0],
                        [1766217600000, 95000.5],
                    ],
                },
            }),
            credentials=creds,
        )

    def test_requires_key_for_configured(self):
        p = self._provider()
        assert p.is_configured is False
        with pytest.raises(Exception):
            p.require_configured()

    def test_quotes_with_key(self):
        p = self._provider("test-key")
        res = p.get_quotes([BTC])
        assert len(res.records) == 1
        payload = res.records[0].payload
        assert payload["current_price"] == 95000.25

    def test_api_key_header_sent_not_in_payload(self):
        p = self._provider("super-secret-key")
        p.get_quotes([BTC])
        t = p.http.transport
        last = t.calls[-1]
        assert last["headers"].get("x-cg-demo-api-key") == "super-secret-key"
        # key never appears in record payloads
        assert "super-secret-key" not in json.dumps(
            [r.payload for r in p.get_quotes([BTC]).records]
        )

    def test_slug_from_provider_symbols(self):
        p = self._provider("k")
        p.get_quotes([BTC])
        url = p.http.transport.calls[-1]["url"]
        assert "ids=bitcoin" in url

    def test_close_series_market_chart(self):
        p = self._provider("k")
        res = p.get_close_series(
            BTC, start="2026-12-18", end="2026-12-19"
        )
        assert len(res.records) == 2
        assert res.records[0].payload["ts_ms"] == 1766131200000

    def test_missing_key_no_header(self):
        p = self._provider()
        # bypass require_configured by calling internals is not done —
        # instead ensure configured state blocks the call
        from omar_acquire.errors import ProviderNotConfiguredError

        with pytest.raises(ProviderNotConfiguredError):
            p.get_quotes([BTC])

    def test_http_error_mapped(self):
        t = MockTransport()
        t.add("https://api.coingecko.com", HttpResponse(
            status=500, headers={}, body=b"err",
            url="https://api.coingecko.com/x",
        ))
        p = CoinGeckoProvider(
            http=SafeHttpClient(transport=t),
            credentials=CredentialLoader({"COINGECKO_API_KEY": "k"}),
        )
        with pytest.raises(ProviderHttpError):
            p.get_quotes([BTC])
