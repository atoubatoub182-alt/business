"""Shared helpers for the Phase 1.4 acquisition test suite.

Everything is offline: deterministic mock providers, recorded HTTP
fixtures via MockTransport, local SQLite under tmp dirs. Test success
never depends on internet access, credentials, or paid services.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omar_core import CoreEngine  # noqa: E402
from omar_data import DataInfrastructureModule  # noqa: E402

from omar_acquire.http import MockTransport  # noqa: E402
from omar_acquire.instruments import Instrument  # noqa: E402
from omar_acquire.module import DataAcquisitionModule  # noqa: E402
from omar_acquire.orchestration import (  # noqa: E402
    AcquisitionEngine,
    AcquisitionRequest,
    JobReport,
)
from omar_acquire.types import DataCategory  # noqa: E402

DEFAULT_INSTRUMENTS: list[dict[str, Any]] = [
    {
        "symbol": "AAPL",
        "asset_class": "equity",
        "exchange": "NASDAQ",
        "quote_currency": "USD",
    },
    {
        "symbol": "EURUSD",
        "asset_class": "fx",
        "exchange": "ECB",
        "base_currency": "EUR",
        "quote_currency": "USD",
    },
    {
        "symbol": "BTC",
        "asset_class": "crypto",
        "quote_currency": "USD",
        "provider_symbols": {"coingecko": "bitcoin"},
    },
]


def make_acquire_engine(
    tmp_path: Path,
    *,
    module_cfg: Mapping[str, Any] | None = None,
    providers: Mapping[str, Any] | None = None,
    start: bool = True,
    with_data: bool = True,
) -> tuple[CoreEngine, DataAcquisitionModule, DataInfrastructureModule | None]:
    """Engine hosting the data module + acquisition module.

    ``providers`` defaults to enabling the deterministic mock provider.
    Pass ``providers={}`` to test the unconfigured default state.
    """
    cfg: dict[str, Any] = {"modules": {}}
    if with_data:
        cfg["modules"]["data.infrastructure"] = {
            "database": {"path": str(tmp_path / "db.sqlite3")},
            "storage": {"root": str(tmp_path / "storage")},
            "backup": {"dir": str(tmp_path / "backups")},
        }
    acq_cfg: dict[str, Any] = dict(module_cfg or {})
    if providers is None:
        # generous local limits so batch tests are not throttled by
        # the conservative default spec (5 rps would cap throughput)
        acq_cfg.setdefault("providers", {
            "mock": {
                "rate_limit": {
                    "requests": 1000,
                    "per_seconds": 1000.0,
                    "daily_limit": 1_000_000,
                    "concurrency": 8,
                }
            }
        })
    else:
        acq_cfg["providers"] = dict(providers)
    acq_cfg.setdefault("instruments", list(DEFAULT_INSTRUMENTS))
    cfg["modules"]["data.acquisition"] = acq_cfg

    engine = CoreEngine(cfg)
    data_mod = DataInfrastructureModule() if with_data else None
    acq_mod = DataAcquisitionModule()
    if data_mod is not None:
        engine.register_module(data_mod)
    engine.register_module(acq_mod)
    if start:
        engine.start()
    return engine, acq_mod, data_mod


def get_engine(acq_mod: DataAcquisitionModule) -> AcquisitionEngine:
    return acq_mod.engine


def equity(acq_mod: DataAcquisitionModule | None = None, symbol: str = "AAPL") -> Instrument:
    # identical content to DEFAULT_INSTRUMENTS so re-registration is
    # idempotent (registry rejects differing content on purpose)
    return Instrument.create(
        symbol, "equity", exchange="NASDAQ", quote_currency="USD"
    )


def quote_request(
    inst: Instrument,
    *,
    provider_id: str = "mock",
    force: bool = True,
    **kwargs: Any,
) -> AcquisitionRequest:
    return AcquisitionRequest(
        category=DataCategory.MARKET_DATA,
        instrument=inst,
        provider_id=provider_id,
        force=force,
        **kwargs,
    )


def run_one(
    acq_mod: DataAcquisitionModule,
    request: AcquisitionRequest,
    **kwargs: Any,
) -> JobReport:
    return acq_mod.engine.run([request], **kwargs)


def recorded_transport(pairs: list[tuple[str, Any]]) -> MockTransport:
    """MockTransport with (url_prefix, response) routes, longest-prefix
    matching handled by MockTransport itself."""
    t = MockTransport()
    for prefix, resp in pairs:
        t.add(prefix, resp)
    return t
