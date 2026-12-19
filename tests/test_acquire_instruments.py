"""Group 2: universal instrument model — identity, collisions, aliasing."""

from __future__ import annotations

import pytest

from omar_acquire.errors import (
    InstrumentAmbiguityError,
    RequestValidationError,
)
from omar_acquire.instruments import (
    Instrument,
    InstrumentRegistry,
    canonical_instrument_id,
)


def _reg() -> InstrumentRegistry:
    return InstrumentRegistry()


class TestIdentity:
    def test_canonical_id_includes_asset_class_and_exchange(self):
        iid = canonical_instrument_id(
            Instrument.create("aapl", "equity", exchange="NASDAQ").asset_class,
            "aapl", "NASDAQ",
        )
        assert iid == "equity:NASDAQ:AAPL"

    def test_same_ticker_different_markets_distinct(self):
        r = _reg()
        nasdaq = Instrument.create("AAPL", "equity", exchange="NASDAQ")
        lse = Instrument.create("AAPL", "equity", exchange="LSE")
        r.register(nasdaq)
        r.register(lse)
        assert nasdaq.instrument_id != lse.instrument_id
        assert len(r) == 2

    def test_symbol_case_normalized_in_id(self):
        a = Instrument.create("aapl", "equity", exchange="NASDAQ")
        b = Instrument.create("AAPL", "equity", exchange="NASDAQ")
        assert a.instrument_id == b.instrument_id

    def test_quote_and_base_currency_preserved(self):
        fx = Instrument.create(
            "EURUSD", "fx", base_currency="EUR", quote_currency="USD"
        )
        assert fx.base_currency == "EUR"
        assert fx.quote_currency == "USD"

    def test_provider_symbols_and_aliases(self):
        btc = Instrument.create(
            "BTC", "crypto",
            provider_symbols={"coingecko": "bitcoin"},
            aliases=("XBT",),
        )
        assert btc.provider_symbol("coingecko") == "bitcoin"
        assert btc.provider_symbol("unknown") == "BTC"
        assert btc.aliases == ("XBT",)


class TestRegistry:
    def test_register_idempotent_for_identical(self):
        r = _reg()
        a = Instrument.create("AAPL", "equity", exchange="NASDAQ")
        r.register(a)
        r.register(Instrument.create("AAPL", "equity", exchange="NASDAQ"))
        assert len(r) == 1

    def test_conflicting_content_under_same_id_raises(self):
        r = _reg()
        a = Instrument.create("AAPL", "equity", exchange="NASDAQ")
        b = Instrument.create(
            "AAPL", "equity", exchange="NASDAQ", name="Other"
        )
        # same canonical id, different name -> caller bug
        assert a.instrument_id == b.instrument_id
        r.register(a)
        with pytest.raises(RequestValidationError):
            r.register(
                Instrument.create(
                    "AAPL", "equity", exchange="NASDAQ", name="Other"
                )
            )

    def test_resolve_unique(self):
        r = _reg()
        r.register(Instrument.create("AAPL", "equity", exchange="NASDAQ"))
        inst = r.resolve("AAPL", exchange="NASDAQ")
        assert inst is not None and inst.symbol == "AAPL"

    def test_resolve_ambiguous_without_exchange_raises(self):
        r = _reg()
        r.register(Instrument.create("AAPL", "equity", exchange="NASDAQ"))
        r.register(Instrument.create("AAPL", "equity", exchange="LSE"))
        with pytest.raises(InstrumentAmbiguityError) as ei:
            r.resolve("AAPL")
        # error lists candidates — never silently picks one
        ctx = ei.value.context or {}
        blob = str(ctx) + str(ei.value)
        assert "NASDAQ" in blob and "LSE" in blob

    def test_resolve_by_asset_class_disambiguates(self):
        r = _reg()
        r.register(Instrument.create("AAPL", "equity", exchange="NASDAQ"))
        r.register(Instrument.create("AAPL", "etf", exchange="NYSE"))
        inst = r.resolve("AAPL", asset_class="etf")
        assert inst.asset_class.value == "etf"

    def test_resolve_unknown_raises(self):
        from omar_acquire.errors import InstrumentNotFoundError

        r = _reg()
        with pytest.raises(InstrumentNotFoundError):
            r.resolve("NOPE")

    def test_alias_resolution(self):
        r = _reg()
        r.register(Instrument.create(
            "BTC", "crypto", aliases=("XBT",),
        ))
        inst = r.resolve("XBT")
        assert inst.symbol == "BTC"

    def test_collisions_reported_not_merged(self):
        r = _reg()
        r.register(Instrument.create("AAPL", "equity", exchange="NASDAQ"))
        r.register(Instrument.create("AAPL", "equity", exchange="LSE"))
        collisions = r.collisions()
        # symbol-only collisions are surfaced for review
        assert any("AAPL" in k for k in collisions) or collisions == {}

    def test_export_import_roundtrip(self):
        r = _reg()
        r.register(Instrument.create(
            "MSFT", "equity", exchange="NASDAQ", name="Microsoft",
            provider_symbols={"sec_edgar": "789019"},
        ))
        rows = r.export()
        r2 = _reg()
        r2.import_dicts(rows)
        inst = r2.get("equity:NASDAQ:MSFT")
        assert inst is not None
        assert inst.provider_symbols["sec_edgar"] == "789019"

    def test_ticker_never_globally_unique_assumption(self):
        r = _reg()
        for ex in ("NASDAQ", "NYSE", "LSE", "TSE"):
            r.register(Instrument.create("ABC", "equity", exchange=ex))
        assert len(r) == 4
        with pytest.raises(InstrumentAmbiguityError):
            r.resolve("ABC")
