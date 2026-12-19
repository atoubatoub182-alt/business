"""Group 26: cross-source conflict detection — competing values
preserved, shared upstream flagged, conflict events emitted."""

from __future__ import annotations

from decimal import Decimal

from acquire_utils import equity, make_acquire_engine, quote_request
from omar_acquire.orchestration import AcquisitionRequest
from omar_acquire.types import DataCategory


def _ohlcv_request(inst, provider_id="mock"):
    from omar_acquire.orchestration import AcquisitionRequest
    from omar_acquire.types import DataCategory

    return AcquisitionRequest(
        category=DataCategory.MARKET_DATA,
        instrument=inst,
        provider_id=provider_id,
        start="2026-12-18",
        end="2026-12-18",
        interval="1d",
        force=True,
    )


class TestConflictDetection:
    def test_two_providers_same_slot_conflict_event(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            events = []
            engine.events.subscribe(
                "data.conflict_detected", lambda ev: events.append(ev.payload)
            )
            inst = equity()
            acq.instruments.register(inst)
            from dataclasses import replace

            from omar_acquire.providers import MockProvider

            # rival returns wildly different closes for the same day
            class Rival(MockProvider):
                metadata = replace(
                    MockProvider.metadata, provider_id="rival"
                )

                def get_ohlcv(self, instrument, *, start, end, interval):
                    from omar_acquire.types import RawRecord

                    return self._result(
                        [RawRecord(payload={
                            "date": start,
                            "open": "5000", "high": "5100",
                            "low": "4900", "close": "5000",
                            "volume": "10",
                            "adjusted": False,
                        })],
                        source_ref="rival://bar",
                    )

            acq.registry.register(Rival(seed=7))
            # provider A stores the slot
            job_a = acq.engine.run([_ohlcv_request(inst)])
            assert job_a.status.value == "COMPLETED"
            # provider B stores the SAME slot with a different close
            job_b = acq.engine.run([_ohlcv_request(inst, "rival")])
            assert job_b.status.value == "COMPLETED"
            m = acq.metrics()
            assert m["conflicts"] >= 1 or events, (
                "same-slot disagreement must surface as conflict"
            )
            if events:
                payload = events[0]
                assert payload["instrument_id"] == inst.instrument_id
                assert len(payload["values"]) >= 2
                # both values present — neither overwritten
                vals = {v["source"]: v["value"] for v in payload["values"]}
                assert len(vals) >= 2
        finally:
            engine.stop()

    def test_competing_values_preserved_in_store(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            inst = equity()
            acq.instruments.register(inst)
            store = engine.get_service("acquisition.store")
            acq.engine.run([_ohlcv_request(inst)])
            # simulate a second provider's view of the same slot
            from datetime import datetime, timezone

            store.upsert_price({
                "instrument_id": inst.instrument_id,
                "interval": "1d",
                "ts": datetime(2026, 12, 18, tzinfo=timezone.utc),
                "open": Decimal("100"),
                "high": Decimal("106"),
                "low": Decimal("99"),
                "close": Decimal("105"),   # disagrees with provider A
                "volume": Decimal("999"),
                "currency": "USD",
                "provider_id": "competing-source",
            })
            rows = store.list_prices(
                instrument_id=inst.instrument_id, interval="1d",
                start="2026-12-18", end="2026-12-18",
            )
            closes = {r["provider_id"]: float(r["close"]) for r in rows}
            assert "competing-source" in closes
            # both values survive — neither overwrites the other
            assert len(closes) >= 2
        finally:
            engine.stop()


class TestSharedUpstream:
    def test_repetition_from_shared_origin_not_verification(self):
        from omar_acquire.quality import QualityEngine

        e = QualityEngine()
        e.set_source_origin("reprint-a", "wire-x")
        e.set_source_origin("reprint-b", "wire-x")
        e.set_source_origin("independent", "wire-y")
        rep = e.compare_sources([
            ("reprint-a", Decimal("100"), {}),
            ("reprint-b", Decimal("100"), {}),
            ("independent", Decimal("108"), {}),
        ])
        # two reprints of wire-x + one independent disagreement:
        # conflict stands; repetition is NOT counted as correctness
        assert rep["conflict"] is True
        assert rep["shared_upstream"] is True
        assert rep["independent_sources"] == 2

    def test_origin_registered_per_source(self):
        from omar_acquire.quality import QualityEngine

        e = QualityEngine()
        assert e.source_origin("unknown") == "unknown"
        e.set_source_origin("a", "upstream")
        assert e.source_origin("a") == "upstream"
        assert e.source_origin("b") == "b"


class TestQualityConflictStatus:
    def test_conflicted_status_available(self):
        from omar_acquire.types import QualityStatus

        assert QualityStatus.CONFLICTED.value == "CONFLICTED"

    def test_conflict_record_carries_status(self, tmp_path):
        engine, acq, _ = make_acquire_engine(tmp_path)
        try:
            from omar_acquire.quality import QualityEngine
            from omar_acquire.types import QualityStatus

            e = QualityEngine()
            rep = e.compare_sources([
                ("a", Decimal("100"), {}),
                ("b", Decimal("120"), {}),
            ])
            assert rep["status"] == QualityStatus.CONFLICTED.value
            # every competing value kept with provenance
            assert {v["source"] for v in rep["values"]} == {"a", "b"}
        finally:
            engine.stop()
