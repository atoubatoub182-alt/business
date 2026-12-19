"""Group 12: MockProvider — deterministic fixtures, failure injection,
call recording (the offline backbone of the whole suite)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from omar_acquire.errors import ProviderHttpError, ProviderTransportError
from omar_acquire.instruments import Instrument
from omar_acquire.providers import FailingProvider, MockProvider
from omar_acquire.types import DataCategory

AAPL = Instrument.create("AAPL", "equity", exchange="NASDAQ",
                         quote_currency="USD")


class TestDeterminism:
    def test_quotes_deterministic_per_seed(self):
        a = MockProvider(seed=42)
        b = MockProvider(seed=42)
        ra = a.get_quotes([AAPL])
        rb = b.get_quotes([AAPL])
        assert [r.payload for r in ra.records] == [
            r.payload for r in rb.records
        ]

    def test_quotes_shape(self):
        p = MockProvider()
        res = p.get_quotes([AAPL])
        assert len(res.records) == 1
        payload = res.records[0].payload
        assert Decimal(payload["price"]) > 0
        assert payload["currency"] == "USD"
        assert "ts" in payload

    def test_ohlcv_bars_invariants(self):
        p = MockProvider()
        res = p.get_ohlcv(AAPL, start="2026-12-01", end="2026-12-05",
                          interval="1d")
        assert len(res.records) == 5
        for r in res.records:
            pl = r.payload
            assert Decimal(pl["low"]) <= Decimal(pl["close"]) <= Decimal(
                pl["high"]
            )

    def test_close_series_shape(self):
        p = MockProvider()
        res = p.get_close_series(AAPL, start="2026-12-01",
                                 end="2026-12-03")
        assert len(res.records) == 3
        assert "rate" in res.records[0].payload

    def test_all_capabilities_produce_records(self):
        p = MockProvider()
        assert p.get_quotes([AAPL]).records
        assert p.get_ohlcv(AAPL, start="2026-12-01", end="2026-12-02",
                           interval="1d").records
        assert p.get_close_series(AAPL, start="2026-12-01",
                                  end="2026-12-02").records
        assert p.get_company_profile(AAPL).records
        assert p.get_financial_statements(AAPL).records
        assert p.get_news({"q": "x"}).records
        assert p.get_macro_series(
            "inflation", geography="US",
            start="2020", end="2026",
        ).records
        assert p.get_economic_calendar(
            start="2026-12-01", end="2026-12-31"
        ).records
        assert p.get_filings(AAPL).records
        assert p.get_shariah_inputs(AAPL).records

    def test_macro_missing_value_is_none(self):
        p = MockProvider()
        res = p.get_macro_series("inflation", geography="US",
                                 start="2020", end="2026")
        values = [r.payload.get("value") for r in res.records]
        assert None in values  # missing observation preserved

    def test_metadata_serves_every_category(self):
        caps = MockProvider.metadata.capabilities
        for cat in DataCategory:
            assert caps.serves(category=cat)

    def test_serves_all_asset_classes(self):
        caps = MockProvider.metadata.capabilities
        from omar_acquire.types import AssetClass

        for ac in AssetClass:
            assert caps.serves(asset_class=ac)


class TestFailureInjection:
    def test_fail_next_once_then_recover(self):
        p = MockProvider()
        p.fail_next(1, ProviderTransportError("injected"))
        with pytest.raises(ProviderTransportError):
            p.get_quotes([AAPL])
        res = p.get_quotes([AAPL])  # recovered
        assert res.records

    def test_always_fail(self):
        p = MockProvider()
        p.always_fail = ProviderHttpError("down", status=500)
        with pytest.raises(ProviderHttpError):
            p.get_quotes([AAPL])
        with pytest.raises(ProviderHttpError):
            p.get_news({})

    def test_failing_provider_always_fails(self):
        p = FailingProvider()
        with pytest.raises(ProviderTransportError):
            p.get_quotes([AAPL])

    def test_call_recording(self):
        p = MockProvider()
        p.get_quotes([AAPL])
        p.get_news({})
        ops = [c["op"] for c in p.calls]
        assert ops == ["get_quotes", "get_news"]


class TestRateLimitedDouble:
    def test_throttles_n_times(self):
        from omar_acquire.providers import RateLimitedProvider
        from omar_acquire.errors import ProviderRateLimitError

        p = RateLimitedProvider(throttle_times=1)
        with pytest.raises(ProviderRateLimitError):
            p.get_quotes([AAPL])
        assert p.get_quotes([AAPL]).records
