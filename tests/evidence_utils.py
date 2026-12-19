"""Shared helpers for the Phase 1.5 evidence test suite.

100% offline: local SQLite under tmp dirs, deterministic fixtures, no
network, no credentials, no AI service (tests that need AI inject a
fake ``invoke`` callable).
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omar_core import CoreEngine  # noqa: E402
from omar_data import DataInfrastructureModule  # noqa: E402

from omar_evidence import (  # noqa: E402
    ClaimCategory,
    EvidenceTruthModule,
    EvidenceType,
)

UTC = timezone.utc

DEFAULT_SOURCES: list[dict[str, Any]] = [
    {
        "source_id": "sec_edgar",
        "source_type": "regulatory",
        "organization": "U.S. Securities and Exchange Commission",
        "official": True,
        "primary": True,
        "categories": ["disclosure", "fundamental"],
    },
    {
        "source_id": "ecb",
        "source_type": "central_bank",
        "organization": "European Central Bank",
        "official": True,
        "primary": True,
        "categories": ["macro", "market_data"],
    },
    {
        "source_id": "wire_a",
        "source_type": "news_provider",
        "organization": "Wire Service A",
        "official": False,
        "primary": False,
        "categories": ["news", "fundamental"],
    },
    {
        "source_id": "wire_b",
        "source_type": "news_provider",
        "organization": "Wire Service B",
        "official": False,
        "primary": False,
        "categories": ["news", "fundamental"],
    },
    {
        "source_id": "aggregator",
        "source_type": "aggregator",
        "organization": "Data Aggregator Inc.",
        "official": False,
        "primary": False,
        "categories": ["market_data"],
    },
]


def make_evidence_engine(
    tmp_path: Path,
    *,
    module_cfg: Mapping[str, Any] | None = None,
    start: bool = True,
    with_data: bool = True,
    with_acquire: bool = False,
    seed_sources: bool = True,
) -> tuple[CoreEngine, EvidenceTruthModule, DataInfrastructureModule | None]:
    """Engine hosting data.infrastructure + evidence.truth."""
    cfg: dict[str, Any] = {"modules": {}}
    data_mod: DataInfrastructureModule | None = None
    if with_data:
        cfg["modules"]["data.infrastructure"] = {
            "database": {"path": str(tmp_path / "db.sqlite3")},
            "storage": {"root": str(tmp_path / "storage")},
            "backup": {"dir": str(tmp_path / "backups")},
        }
    cfg["modules"]["evidence.truth"] = dict(module_cfg or {})

    engine = CoreEngine(cfg)
    if with_data:
        data_mod = DataInfrastructureModule()
        engine.register_module(data_mod)
    if with_acquire:
        from omar_acquire import DataAcquisitionModule
        cfg["modules"]["data.acquisition"] = {
            "providers": {"mock": {}},
            "instruments": [
                {"symbol": "AAPL", "asset_class": "equity",
                 "exchange": "NASDAQ", "quote_currency": "USD"},
            ],
        }
        # acquisition needs its own engine config — rebuild plan by
        # registering after config already set (CoreEngine reads
        # modules config at construction, so set it there)
        engine = CoreEngine(cfg)
        if data_mod is not None:
            engine.register_module(data_mod)
        engine.register_module(DataAcquisitionModule())
    ev_mod = EvidenceTruthModule()
    engine.register_module(ev_mod)
    if start:
        engine.start()
        if seed_sources:
            for src in DEFAULT_SOURCES:
                ev_mod.sources.register(**src)
    return engine, ev_mod, data_mod


def close(engine: CoreEngine) -> None:
    try:
        engine.stop()
    except Exception:
        pass


def ts(minutes: int = 0, base: datetime | None = None) -> datetime:
    base = base or datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    return base + timedelta(minutes=minutes)


def market_evidence(
    mod: EvidenceTruthModule,
    *,
    evidence_id: str = "",
    source_id: str = "aggregator",
    instrument_id: str = "equity:NASDAQ:AAPL",
    close: str = "100.00",
    published: datetime | None = None,
    acquired: datetime | None = None,
    interval: str = "1d",
    day: str = "2026-12-17",
    adjusted: bool = False,
    currency: str = "USD",
    subject: str = "",
    valid_until: str | None = None,
    extra: Mapping[str, Any] | None = None,
):
    """Record one market observation through the registry."""
    published = published or ts(-60)
    acquired = acquired or published
    payload: dict[str, Any] = {
        "ts": f"{day}T21:00:00+00:00",
        "close": close,
        "interval": interval,
        "adjusted": adjusted,
        "latency": "eod",
        "subject": instrument_id,
        **dict(extra or {}),
    }
    return mod.record_evidence(
        evidence_id=evidence_id or None,
        evidence_type=EvidenceType.MARKET_OBSERVATION,
        source_id=source_id,
        payload=payload,
        acquired_at=acquired,
        published_at=published,
        instrument_id=instrument_id,
        currency=currency,
        subject=subject or instrument_id,
        metric="close",
        value=close,
        period=day,
        reporting_period=day,
        valid_until=valid_until,
    )


def quote_claim(
    mod: EvidenceTruthModule,
    *,
    claim_id: str = "clm-aapl-close",
    value: str = "100.00",
    subject: str = "equity:NASDAQ:AAPL",
    predicate: str = "close",
    period_day: str = "2026-12-17",
    text: str = "",
):
    return mod.claims.create(
        claim_id=claim_id,
        text=text or f"AAPL close was {value} on {period_day}",
        category=ClaimCategory.MARKET_DATA,
        subject=subject,
        predicate=predicate,
        value=value,
        currency="USD",
        period_start=f"{period_day}T00:00:00+00:00",
        period_end=f"{period_day}T23:59:59+00:00",
    )[0]
