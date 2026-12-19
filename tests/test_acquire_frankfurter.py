"""Group 13: Frankfurter connector — recorded fixtures, keyless auth,
honest EOD/delayed labeling (docs-verified 2026-12-19)."""

from __future__ import annotations

import json

import pytest

from omar_acquire.errors import ProviderHttpError, ProviderRateLimitError
from omar_acquire.http import HttpResponse, MockTransport, SafeHttpClient
from omar_acquire.instruments import Instrument
from omar_acquire.providers import FrankfurterProvider
from omar_acquire.security import CredentialLoader
from omar_acquire.types import DataCategory, DataLatency

EURUSD = Instrument.create(
    "EURUSD", "fx", base_currency="EUR", quote_currency="USD"
)


def _client(payload, status=200, headers=None) -> SafeHttpClient:
    body = payload if isinstance(payload, bytes) else json.dumps(
        payload
    ).encode()
    t = MockTransport()
    t.add(
        "https://api.frankfurter.dev/v2/rates",
        HttpResponse(status=status,
                     headers=headers or {"content-type": "application/json"},
                     body=body,
                     url="https://api.frankfurter.dev/v2/rates"),
    )
    return SafeHttpClient(transport=t)


def _provider(client) -> FrankfurterProvider:
    return FrankfurterProvider(http=client,
                               credentials=CredentialLoader({}))


class TestMetadataHonesty:
    def test_no_api_key_required(self):
        from omar_acquire.types import AuthRequirement

        assert FrankfurterProvider.metadata.auth is AuthRequirement.NONE

    def test_never_claims_realtime(self):
        caps = FrankfurterProvider.metadata.capabilities
        assert caps.realtime is False
        assert caps.latency in (DataLatency.EOD, DataLatency.DELAYED)

    def test_serves_fx_market_data_and_macro(self):
        caps = FrankfurterProvider.metadata.capabilities
        assert caps.serves(category=DataCategory.MARKET_DATA)
        assert caps.serves(category=DataCategory.MACRO)

    def test_verification_recorded(self):
        v = FrankfurterProvider.metadata.verification
        assert v.docs_url
        assert v.docs_verified_on == "2026-12-19"


class TestQuotes:
    def test_parses_rate_list(self):
        p = _provider(_client([
            {"date": "2026-12-18", "base": "EUR", "quote": "USD",
             "rate": 1.05},
        ]))
        res = p.get_quotes([EURUSD])
        assert len(res.records) == 1
        assert res.records[0].payload["rate"] == 1.05
        assert res.source.provider_id == "frankfurter"
        assert res.source.data_latency is DataLatency.EOD

    def test_batch_multiple_quotes_one_call(self):
        p = _provider(_client([
            {"date": "2026-12-18", "base": "EUR", "quote": "USD",
             "rate": 1.05},
            {"date": "2026-12-18", "base": "EUR", "quote": "GBP",
             "rate": 0.85},
        ]))
        res = p.get_quotes([EURUSD])
        assert len(res.records) == 2

    def test_http_error_mapped(self):
        p = _provider(_client(b"busy", status=429,
                              headers={"retry-after": "3"}))
        with pytest.raises(ProviderRateLimitError) as ei:
            p.get_quotes([EURUSD])
        assert ei.value.retry_after == 3.0

    def test_server_error_mapped(self):
        p = _provider(_client(b"oops", status=503))
        with pytest.raises(ProviderHttpError):
            p.get_quotes([EURUSD])

    def test_non_list_response_rejected(self):
        p = _provider(_client({"error": "bad"}))
        from omar_acquire.errors import ProviderProtocolError

        with pytest.raises(ProviderProtocolError):
            p.get_quotes([EURUSD])

    def test_invalid_json_rejected(self):
        p = _provider(_client(b"not-json"))
        from omar_acquire.errors import ProviderProtocolError

        with pytest.raises(ProviderProtocolError):
            p.get_quotes([EURUSD])


class TestCloseSeries:
    def test_series_records(self):
        p = _provider(_client([
            {"date": "2026-12-17", "base": "EUR", "quote": "USD",
             "rate": 1.04},
            {"date": "2026-12-18", "base": "EUR", "quote": "USD",
             "rate": 1.05},
        ]))
        res = p.get_close_series(EURUSD, start="2026-12-17",
                                 end="2026-12-18")
        assert len(res.records) == 2
        assert res.source.source_ref == "frankfurter://series/EURUSD"

    def test_records_success_advances_status(self):
        p = _provider(_client([
            {"date": "2026-12-18", "base": "EUR", "quote": "USD",
             "rate": 1.05},
        ]))
        from omar_acquire.types import ProviderStatus

        p.get_quotes([EURUSD])
        assert p.health.status is ProviderStatus.OPERATIONAL
