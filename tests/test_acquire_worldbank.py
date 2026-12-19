"""Group 15: World Bank connector — indicator aliases, documented
pagination shape, missing values preserved as None."""

from __future__ import annotations

import json

import pytest

from omar_acquire.errors import (
    ProviderProtocolError,
    RequestValidationError,
)
from omar_acquire.http import HttpResponse, MockTransport, SafeHttpClient
from omar_acquire.providers import WorldBankProvider
from omar_acquire.security import CredentialLoader
from omar_acquire.types import AuthRequirement, DataCategory, DataLatency


def _provider(rows) -> WorldBankProvider:
    payload = [
        {"page": 1, "pages": 1, "per_page": 1000, "total": len(rows)},
        rows,
    ]
    t = MockTransport()
    t.add(
        "https://api.worldbank.org/v2/country/",
        HttpResponse(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(payload).encode(),
            url="https://api.worldbank.org/v2/country/WLD/indicator/x",
        ),
    )
    return WorldBankProvider(
        http=SafeHttpClient(transport=t),
        credentials=CredentialLoader({}),
    )


def _row(date, value, geo="World"):
    return {
        "date": date,
        "value": value,
        "unit": "",
        "country": {"value": geo},
        "indicator": {"value": "Consumer price index"},
    }


class TestMetadataHonesty:
    def test_no_key_required(self):
        assert WorldBankProvider.metadata.auth is AuthRequirement.NONE

    def test_serves_macro_and_calendar(self):
        caps = WorldBankProvider.metadata.capabilities
        assert caps.serves(category=DataCategory.MACRO)

    def test_not_realtime(self):
        caps = WorldBankProvider.metadata.capabilities
        assert caps.realtime is False
        assert caps.latency is not DataLatency.REALTIME


class TestIndicators:
    def test_alias_mapping(self):
        assert WorldBankProvider.indicator_code("gdp") == "NY.GDP.MKTP.CD"
        assert WorldBankProvider.indicator_code(
            "inflation"
        ) == "FP.CPI.TOTL.ZG"

    def test_raw_code_accepted(self):
        assert WorldBankProvider.indicator_code(
            "FP.CPI.TOTL.ZG"
        ) == "FP.CPI.TOTL.ZG"

    def test_unknown_alias_raises_with_known_list(self):
        with pytest.raises(RequestValidationError) as ei:
            WorldBankProvider.indicator_code("mystery")
        ctx = ei.value.context or {}
        assert "gdp" in ctx.get("known", [])


class TestSeries:
    def test_parses_documented_shape(self):
        p = _provider([_row("2024", 3.2), _row("2023", 4.1)])
        res = p.get_macro_series(
            "inflation", geography="WLD", start="2023", end="2024"
        )
        assert len(res.records) == 2
        payload = res.records[0].payload
        assert payload["series_id"] == "WLD.FP.CPI.TOTL.ZG"
        assert payload["period"] in ("2024", "2023")
        assert res.source.provider_id == "worldbank"

    def test_missing_value_preserved_never_zero(self):
        p = _provider([_row("2024", None), _row("2023", 4.1)])
        res = p.get_macro_series(
            "inflation", geography="WLD", start="2023", end="2024"
        )
        values = {r.payload["period"]: r.payload["value"]
                  for r in res.records}
        assert values["2024"] is None
        assert values["2023"] == 4.1

    def test_bad_shape_rejected(self):
        t = MockTransport()
        t.add("https://api.worldbank.org", HttpResponse(
            status=200, headers={}, body=b'{"unexpected": "object"}',
            url="https://api.worldbank.org/x",
        ))
        p = WorldBankProvider(
            http=SafeHttpClient(transport=t),
            credentials=CredentialLoader({}),
        )
        with pytest.raises(ProviderProtocolError):
            p.get_macro_series(
                "inflation", geography="WLD", start="2023", end="2024"
            )

    def test_missing_rows_list_rejected(self):
        t = MockTransport()
        t.add("https://api.worldbank.org", HttpResponse(
            status=200, headers={},
            body=json.dumps([{"page": 1}, "not-rows"]).encode(),
            url="https://api.worldbank.org/x",
        ))
        p = WorldBankProvider(
            http=SafeHttpClient(transport=t),
            credentials=CredentialLoader({}),
        )
        with pytest.raises(ProviderProtocolError):
            p.get_macro_series(
                "inflation", geography="WLD", start="2023", end="2024"
            )
