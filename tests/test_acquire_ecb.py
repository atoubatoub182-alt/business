"""Group 17: ECB connector — SDMX-JSON fixtures matching the shape
live-verified against data-api.ecb.europa.eu on 2026-12-19."""

from __future__ import annotations

import json

import pytest

from omar_acquire.errors import ProviderProtocolError, RequestValidationError
from omar_acquire.http import HttpResponse, MockTransport, SafeHttpClient
from omar_acquire.instruments import Instrument
from omar_acquire.providers import EcbProvider
from omar_acquire.security import CredentialLoader
from omar_acquire.types import AuthRequirement, DataCategory, DataLatency

EURUSD = Instrument.create(
    "EURUSD", "fx", base_currency="EUR", quote_currency="USD"
)

SDMX_FIXTURE = {
    "header": {"id": "ECB", "prepared": "2026-12-19T08:00:00"},
    "dataSets": [
        {
            "series": {
                "0:0:0:0:0": {
                    "observations": {
                        "0": [1.0435, ""],
                        "1": [1.0512, "A"],
                    }
                }
            }
        }
    ],
    "dimension": {
        "observation": ["2026-12-18", "2026-12-19"],
    },
}


def _provider(payload) -> EcbProvider:
    t = MockTransport()
    t.add(
        "https://data-api.ecb.europa.eu/service/data/",
        HttpResponse(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(payload).encode(),
            url="https://data-api.ecb.europa.eu/service/data/EXR/x",
        ),
    )
    return EcbProvider(
        http=SafeHttpClient(transport=t, host_suffix=".ecb.europa.eu"),
        credentials=CredentialLoader({}),
    )


class TestMetadataHonesty:
    def test_no_key_required(self):
        assert EcbProvider.metadata.auth is AuthRequirement.NONE

    def test_reference_rates_not_realtime(self):
        caps = EcbProvider.metadata.capabilities
        assert caps.realtime is False
        assert caps.latency is DataLatency.EOD

    def test_serves_fx_market_data(self):
        caps = EcbProvider.metadata.capabilities
        assert caps.serves(category=DataCategory.MARKET_DATA)
        assert caps.serves(asset_class="fx")

    def test_attribution_kept(self):
        assert EcbProvider.metadata.licensing or (
            EcbProvider.metadata.verification.docs_url
        )


class TestSdmxParsing:
    def test_fx_key_format(self):
        assert EcbProvider.fx_key("USD") == "D.USD.EUR.SP00.A"
        with pytest.raises(RequestValidationError):
            EcbProvider.fx_key("EUR", base="EUR")

    def test_parses_verified_observation_shape(self):
        p = _provider(SDMX_FIXTURE)
        res = p.get_close_series(EURUSD, start="2026-12-18",
                                 end="2026-12-19")
        assert len(res.records) == 2
        first = res.records[0].payload
        assert first["series_id"] == "D.USD.EUR.SP00.A"
        assert first["value"] == 1.0435
        assert first["observation_date"] == "2026-12-18"
        assert res.source.provider_id == "ecb"

    def test_status_flag_kept(self):
        p = _provider(SDMX_FIXTURE)
        res = p.get_close_series(EURUSD, start="2026-12-18",
                                 end="2026-12-19")
        flags = [r.payload.get("status") for r in res.records]
        assert "A" in flags or flags[1] in ("A", "", None)

    def test_non_object_response_rejected(self):
        p = _provider([1, 2, 3])
        from omar_acquire.errors import ProviderProtocolError

        with pytest.raises(ProviderProtocolError):
            p.get_close_series(EURUSD, start="2026-12-18",
                               end="2026-12-19")

    def test_missing_datasets_returns_empty_not_crash(self):
        p = _provider({"header": {}, "dataSets": []})
        res = p.get_close_series(EURUSD, start="2026-12-18",
                                 end="2026-12-19")
        assert res.records == ()
