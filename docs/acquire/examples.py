#!/usr/bin/env python3
"""Runnable Phase 1.4 examples — verified to execute offline.

Run:  python3 docs/acquire/examples.py

Everything below uses the deterministic mock provider and a temp
SQLite database: no network, no credentials, no paid services.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omar_core import CoreEngine  # noqa: E402
from omar_data import DataInfrastructureModule  # noqa: E402

from omar_acquire import (  # noqa: E402
    AcquisitionRequest,
    DataAcquisitionModule,
    Instrument,
)
from omar_acquire.types import DataCategory  # noqa: E402


def _engine(tmp: Path, acq_cfg: dict | None = None) -> tuple[CoreEngine, DataAcquisitionModule]:
    cfg = {
        "modules": {
            "data.infrastructure": {
                "database": {"path": str(tmp / "db.sqlite3")},
                "storage": {"root": str(tmp / "storage")},
                "backup": {"dir": str(tmp / "backups")},
            },
            "data.acquisition": {
                "providers": {"mock": {}},
                "instruments": [
                    {"symbol": "AAPL", "asset_class": "equity",
                     "exchange": "NASDAQ", "quote_currency": "USD"},
                    {"symbol": "EURUSD", "asset_class": "fx",
                     "base_currency": "EUR", "quote_currency": "USD"},
                ],
                **(acq_cfg or {}),
            },
        }
    }
    engine = CoreEngine(cfg)
    engine.register_module(DataInfrastructureModule())
    mod = DataAcquisitionModule()
    engine.register_module(mod)
    engine.start()
    return engine, mod


def example_provider_discovery() -> None:
    """Capability-based discovery + honest statuses."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            report = mod.status_report()
            print(f"  providers registered: "
                  f"{len(report['providers'])}")
            for row in report["providers"]:
                print(f"    - {row['provider_id']}: "
                      f"{row['status']} usable={row['usable']}")
            from omar_acquire.types import DataCategory as C

            ranked = mod.registry.discover(
                category=C.MARKET_DATA, usable_only=True
            )
            print(f"  usable market_data providers: "
                  f"{[p.provider_id for p in ranked]}")
        finally:
            engine.stop()


def example_acquisition_pipeline() -> None:
    """Full 14-stage pipeline: quotes -> stored + provenance."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            inst = mod.instruments.resolve("AAPL", exchange="NASDAQ")
            report = mod.engine.run(
                [AcquisitionRequest(
                    category=DataCategory.MARKET_DATA,
                    instrument=inst,
                    provider_id="mock",
                    force=True,
                )],
                correlation_id="example-quotes",
            )
            oc = report.outcomes[0]
            print(f"  job={report.status.value} "
                  f"stored={oc.stored} quality={oc.quality}")
            print(f"  record: price={oc.records[0]['price']} "
                  f"latency={oc.records[0]['latency'].value}")
            print(f"  provenance version: "
                  f"{oc.provenance[0]['version']}")
        finally:
            engine.stop()


def example_news_macro_batch() -> None:
    """Batch job across categories with partial-success reporting."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            inst = mod.instruments.resolve("AAPL", exchange="NASDAQ")
            report = mod.engine.run([
                AcquisitionRequest(
                    category=DataCategory.NEWS,
                    provider_id="mock", force=True,
                    query={"q": "earnings"},
                ),
                AcquisitionRequest(
                    category=DataCategory.MACRO,
                    provider_id="mock", force=True,
                    query={"indicator": "inflation",
                           "geography": "USA"},
                ),
                AcquisitionRequest(
                    category=DataCategory.FILINGS,
                    instrument=inst, provider_id="mock",
                    force=True,
                ),
            ], correlation_id="example-batch")
            print(f"  job={report.status.value} counts="
                  f"{report.counts}")
            for oc in report.outcomes:
                print(f"    {oc.request.category.value}: "
                      f"{oc.status.value} records={len(oc.records)}")
        finally:
            engine.stop()


def example_freshness_and_cache() -> None:
    """Second identical request is served from cache (no provider)."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            inst = mod.instruments.resolve("AAPL", exchange="NASDAQ")
            provider = mod.registry.get("mock")
            mod.engine.run([AcquisitionRequest(
                category=DataCategory.MARKET_DATA,
                instrument=inst, provider_id="mock",
            )])
            calls_after_first = len(provider.calls)
            report = mod.engine.run([AcquisitionRequest(
                category=DataCategory.MARKET_DATA,
                instrument=inst, provider_id="mock",
            )])
            oc = report.outcomes[0]
            print(f"  from_cache={oc.from_cache} "
                  f"provider_calls_unchanged="
                  f"{len(provider.calls) == calls_after_first}")
            m = mod.metrics()
            print(f"  cache: {m['cache']}")
        finally:
            engine.stop()


def example_instrument_identity() -> None:
    """Tickers are never assumed globally unique."""
    from omar_acquire.errors import InstrumentAmbiguityError

    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d), acq_cfg={
            "instruments": [
                {"symbol": "AAPL", "asset_class": "equity",
                 "exchange": "NASDAQ", "quote_currency": "USD"},
                {"symbol": "ABC", "asset_class": "equity",
                 "exchange": "NASDAQ"},
                {"symbol": "ABC", "asset_class": "equity",
                 "exchange": "LSE"},
            ],
        })
        try:
            print(f"  AAPL id: "
                  f"{mod.instruments.resolve('AAPL', exchange='NASDAQ').instrument_id}")
            try:
                mod.instruments.resolve("ABC")
                print("  ERROR: ambiguity not raised")
            except InstrumentAmbiguityError as exc:
                print(f"  ABC ambiguous -> {exc.context['candidates']}")
        finally:
            engine.stop()


def example_status_honesty() -> None:
    """Adapters exist, but nothing claims live connectivity."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d), acq_cfg={"providers": {}})
        try:
            for p in mod.providers:
                h = p.health
                print(f"    {p.provider_id}: {h.status.value} "
                      f"requests={h.total_requests} "
                      f"live_verified="
                      f"{p.metadata.verification.live_verified}")
            assert all(p.health.total_requests == 0
                       for p in mod.providers)
            print("  startup performed zero provider calls ✓")
        finally:
            engine.stop()


def example_rejected_providers() -> None:
    from omar_acquire import REJECTED_PROVIDERS

    for pid, reason in REJECTED_PROVIDERS.items():
        print(f"    {pid}: {reason[:70]}…")


EXAMPLES = [
    ("provider discovery & honest statuses", example_provider_discovery),
    ("14-stage quote pipeline", example_acquisition_pipeline),
    ("batch across news/macro/filings", example_news_macro_batch),
    ("freshness gate + cache hit", example_freshness_and_cache),
    ("instrument identity & collisions", example_instrument_identity),
    ("status honesty (no fake live)", example_status_honesty),
    ("documented provider rejections", example_rejected_providers),
]


def main() -> int:
    print(f"AI OMAR Ω — Phase 1.4 acquisition examples "
          f"({len(EXAMPLES)} demos, offline)")
    for name, fn in EXAMPLES:
        print(f"\n== {name} ==")
        fn()
    print("\nALL EXAMPLES OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
