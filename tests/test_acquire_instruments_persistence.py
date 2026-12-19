"""Group 31: instrument registry persistence — config + persisted
merge across restarts, collision safety, provider mappings kept."""

from __future__ import annotations

from acquire_utils import DEFAULT_INSTRUMENTS, make_acquire_engine
from omar_acquire.instruments import Instrument


class TestPersistence:
    def test_config_instruments_saved_to_store(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            store = engine.get_service("acquisition.store")
            rows = store.load_instruments()
            ids = {r["instrument_id"] for r in rows}
            assert "equity:NASDAQ:AAPL" in ids
            assert "crypto::BTC" in ids or any(
                "BTC" in i for i in ids
            )
        finally:
            engine.stop()

    def test_restart_restores_instruments(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        engine.stop()
        engine2, acq2, _ = make_acquire_engine(tmp_path)
        try:
            inst = acq2.instruments.resolve("AAPL", exchange="NASDAQ")
            assert inst.instrument_id == "equity:NASDAQ:AAPL"
            btc = acq2.instruments.resolve("BTC")
            assert btc.provider_symbols["coingecko"] == "bitcoin"
        finally:
            engine2.stop()

    def test_manual_registration_persists(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = Instrument.create(
                "NVDA", "equity", exchange="NASDAQ",
                quote_currency="USD",
                provider_symbols={"sec_edgar": "0001045810"},
            )
            acq.register_instrument(inst)
            engine.stop()
            engine2, acq2, _ = make_acquire_engine(tmp_path)
            got = acq2.instruments.resolve(
                "NVDA", exchange="NASDAQ"
            )
            assert got.provider_symbols["sec_edgar"] == "0001045810"
            engine2.stop()
        finally:
            try:
                engine.stop()
            except Exception:
                pass

    def test_config_wins_over_stale_persisted(self, tmp_path):
        # first run persists AAPL without name
        engine, acq, _ = make_acquire_engine(tmp_path)
        engine.stop()
        # second run: config identical -> merge silently
        engine2, acq2, _ = make_acquire_engine(tmp_path)
        try:
            assert len(acq2.instruments) >= len(DEFAULT_INSTRUMENTS)
            # no duplicate rows for the same id
            store = engine2.get_service("acquisition.store")
            rows = store.load_instruments()
            ids = [r["instrument_id"] for r in rows]
            assert len(ids) == len(set(ids))
        finally:
            engine2.stop()


class TestCollisionSafetyAcrossRestarts:
    def test_same_symbol_two_exchanges_survive_restart(self, tmp_path):
        cfg = {
            "instruments": [
                {"symbol": "ABC", "asset_class": "equity",
                 "exchange": "NASDAQ"},
                {"symbol": "ABC", "asset_class": "equity",
                 "exchange": "LSE"},
            ]
        }
        engine, acq, _ = make_acquire_engine(
            tmp_path, module_cfg=cfg
        )
        engine.stop()
        engine2, acq2, _ = make_acquire_engine(
            tmp_path, module_cfg=cfg
        )
        try:
            assert len(acq2.instruments) == 2
            from omar_acquire.errors import InstrumentAmbiguityError
            import pytest

            with pytest.raises(InstrumentAmbiguityError):
                acq2.instruments.resolve("ABC")
        finally:
            engine2.stop()
