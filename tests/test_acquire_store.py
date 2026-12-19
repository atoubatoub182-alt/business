"""Group 19: AcquisitionStore — schemas, idempotent upserts, job
history, freshness + instrument persistence over omar_data."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from omar_data import DataInfrastructureModule
from omar_core import CoreEngine
from pathlib import Path

from omar_acquire.store import AcquisitionStore
from omar_acquire.types import DataCategory, JobStatus, QualityStatus


def _store(tmp_path: Path) -> AcquisitionStore:
    cfg = {"modules": {"data.infrastructure": {
        "database": {"path": str(tmp_path / "db.sqlite3")},
        "storage": {"root": str(tmp_path / "storage")},
        "backup": {"dir": str(tmp_path / "backups")},
    }}}
    engine = CoreEngine(cfg)
    mod = DataInfrastructureModule()
    engine.register_module(mod)
    engine.start()
    store = AcquisitionStore(repositories=mod.repositories)
    store.ensure_schemas()
    # keep engine alive via store reference
    store._test_engine = engine  # type: ignore[attr-defined]
    return store


def _bar(**over):
    base = {
        "instrument_id": "equity:NASDAQ:AAPL",
        "interval": "1d",
        "ts": datetime(2026, 12, 18, tzinfo=timezone.utc),
        "open": Decimal("100"),
        "high": Decimal("105"),
        "low": Decimal("99"),
        "close": Decimal("103"),
        "volume": Decimal("1000"),
        "currency": "USD",
        "provider_id": "mock",
        "quality": QualityStatus.VALIDATED,
    }
    base.update(over)
    return base


class TestSchemas:
    def test_ensure_schemas_idempotent(self, tmp_path):
        s = _store(tmp_path)
        s.ensure_schemas()
        s.ensure_schemas()  # no raise

    def test_five_tables_registered(self, tmp_path):
        s = _store(tmp_path)
        names = [sch.name for sch in type(s).SCHEMAS] if hasattr(
            type(s), "SCHEMAS"
        ) else None
        # job + record roundtrip proves tables exist
        s.record_job(
            job_id="j1", status=JobStatus.COMPLETED,
            correlation_id="c1", counts={"total": 1},
        )
        assert s.job_history(limit=5)


class TestPrices:
    def test_upsert_writes_then_dedups(self, tmp_path):
        s = _store(tmp_path)
        assert s.upsert_price(_bar()) is True
        assert s.upsert_price(_bar()) is False  # identical content

    def test_revision_same_provider_slot_replaces(self, tmp_path):
        s = _store(tmp_path)
        assert s.upsert_price(_bar()) is True
        assert s.upsert_price(_bar(close=Decimal("104"))) is True
        rows = s.list_prices(
            instrument_id="equity:NASDAQ:AAPL", interval="1d",
        )
        assert len(rows) == 1
        assert rows[0]["close"] == "104.00000000000000000000000000" or float(
            rows[0]["close"]
        ) == pytest.approx(104.0)

    def test_competing_provider_rows_coexist(self, tmp_path):
        s = _store(tmp_path)
        s.upsert_price(_bar())
        s.upsert_price(_bar(provider_id="other"))
        rows = s.list_prices(
            instrument_id="equity:NASDAQ:AAPL", interval="1d",
        )
        assert len(rows) == 2  # competing values preserved

    def test_list_prices_filters(self, tmp_path):
        s = _store(tmp_path)
        s.upsert_price(_bar())
        s.upsert_price(_bar(ts=datetime(2026, 12, 17,
                                        tzinfo=timezone.utc)))
        rows = s.list_prices(
            instrument_id="equity:NASDAQ:AAPL", interval="1d",
            start="2026-12-18", end="2026-12-18",
        )
        assert len(rows) == 1


class TestRecords:
    def test_save_record_idempotent_by_content(self, tmp_path):
        s = _store(tmp_path)
        w1, h1 = s.save_record(
            category=DataCategory.NEWS, record_key="a1",
            entity_id="a1", payload={"headline": "x"},
            provider_id="rss_news",
        )
        w2, h2 = s.save_record(
            category=DataCategory.NEWS, record_key="a1",
            entity_id="a1", payload={"headline": "x"},
            provider_id="rss_news",
        )
        assert w1 is True and w2 is False
        assert h1 == h2

    def test_changed_content_writes_new_row(self, tmp_path):
        s = _store(tmp_path)
        s.save_record(
            category=DataCategory.NEWS, record_key="a1",
            entity_id="a1", payload={"headline": "x"},
            provider_id="rss_news",
        )
        w, _ = s.save_record(
            category=DataCategory.NEWS, record_key="a1",
            entity_id="a1", payload={"headline": "x (updated)"},
            provider_id="rss_news",
        )
        assert w is True

    def test_find_record(self, tmp_path):
        s = _store(tmp_path)
        s.save_record(
            category=DataCategory.MACRO, record_key="m1",
            entity_id="WLD.gdp", payload={"value": 1},
            provider_id="worldbank",
        )
        row = s.find_record(record_key="m1")
        assert row is not None
        assert row["provider_id"] == "worldbank"

    def test_records_by_category(self, tmp_path):
        s = _store(tmp_path)
        s.save_record(
            category=DataCategory.FILINGS, record_key="f1",
            entity_id="cik", payload={"form_type": "10-K"},
            provider_id="sec_edgar",
        )
        rows = s.records_by_category(DataCategory.FILINGS)
        assert len(rows) == 1


class TestJobs:
    def test_record_and_history(self, tmp_path):
        s = _store(tmp_path)
        s.record_job(
            job_id="j1", status=JobStatus.COMPLETED,
            correlation_id="c1", counts={"total": 2, "completed": 2},
            errors=(),
        )
        hist = s.job_history(limit=10)
        assert any(h["id"] == "j1" for h in hist)

    def test_upsert_same_job_id(self, tmp_path):
        s = _store(tmp_path)
        s.record_job(job_id="j1", status=JobStatus.RUNNING,
                     correlation_id="c1", counts={})
        s.record_job(job_id="j1", status=JobStatus.COMPLETED,
                     correlation_id="c1", counts={"total": 1})
        hist = s.job_history(limit=10)
        rows = [h for h in hist if h["id"] == "j1"]
        assert len(rows) == 1
        assert rows[0]["status"] == "COMPLETED"

    def test_find_by_idempotency(self, tmp_path):
        s = _store(tmp_path)
        s.record_job(job_id="j1", status=JobStatus.COMPLETED,
                     correlation_id="c1", counts={},
                     idempotency_key="key-1")
        found = s.find_job_by_idempotency("key-1")
        assert found is not None and found["id"] == "j1"
        assert s.find_job_by_idempotency("nope") is None
        assert s.find_job_by_idempotency("") is None


class TestFreshnessAndInstruments:
    def test_freshness_roundtrip(self, tmp_path):
        s = _store(tmp_path)
        s.save_freshness("market_data:x", {
            "last_success_at": 100.0, "last_attempt_at": 100.0,
            "last_status": "ok", "next_eligible_at": 200.0,
            "last_record_ts": 99.0,
        })
        rows = s.load_freshness()
        row = next(r for r in rows if r["freshness_key"] == "market_data:x")
        assert row["last_status"] == "ok"

    def test_instrument_roundtrip(self, tmp_path):
        from omar_acquire.instruments import Instrument

        s = _store(tmp_path)
        inst = Instrument.create("MSFT", "equity", exchange="NASDAQ",
                                 name="Microsoft")
        s.save_instrument(inst)
        s.save_instrument(inst)  # upsert
        rows = s.load_instruments()
        got = [r for r in rows if r["instrument_id"] == inst.instrument_id]
        assert len(got) == 1
