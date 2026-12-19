"""Shared helpers for the Phase 1.6 memory test suite.

100% offline: local SQLite under tmp dirs, deterministic fixtures,
no network, no credentials, no real AI/embedding service (tests that
need one inject deterministic test doubles).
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
    EvidenceTruthModule,
    EvidenceType,
)
from omar_memory import MemoryKnowledgeModule  # noqa: E402

UTC = timezone.utc
#: fixed evaluation instant — tests never depend on wall-clock drift
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def ts(minutes: float = 0.0) -> str:
    """Fixed-clock ISO timestamp (negative = in the past)."""
    return (NOW + timedelta(minutes=minutes)).isoformat(
        timespec="seconds")


def make_memory_engine(
    tmp_path: Path,
    *,
    module_cfg: Mapping[str, Any] | None = None,
    start: bool = True,
    with_evidence: bool = True,
    with_events: list[str] | None = None,
) -> tuple[CoreEngine, MemoryKnowledgeModule]:
    """Build a running engine with data + evidence + memory modules.

    ``with_events`` collects topics into that list (subscribe before
    start so activation events are captured).
    """
    db_path = tmp_path / "memory.sqlite3"
    cfg: dict[str, Any] = {
        "modules": {
            "data.infrastructure": {
                "database": {"path": str(db_path)},
                "storage": {"root": str(tmp_path / "storage")},
                "backup": {"dir": str(tmp_path / "backups")},
            },
            "evidence.truth": {},
            "memory.knowledge": dict(module_cfg or {}),
        }
    }
    engine = CoreEngine(cfg)
    engine.register_module(DataInfrastructureModule())
    mod_evidence = None
    if with_evidence:
        mod_evidence = EvidenceTruthModule()
        engine.register_module(mod_evidence)
    mod = MemoryKnowledgeModule()
    engine.register_module(mod)
    if with_events is not None:
        for topic in with_events:
            engine.events.subscribe(
                topic, lambda e, t=topic: with_events.append(t)
                if False else None)
    if start:
        engine.start()
    return engine, mod


def subscribe(engine: CoreEngine, topics: list[str]
              ) -> list[dict[str, Any]]:
    """Collect payloads of the given topics (subscribe before start)."""
    seen: list[dict[str, Any]] = []

    def make_handler(topic: str):
        def handler(event):
            seen.append({"topic": topic, **dict(event.payload)})
        return handler

    for topic in topics:
        engine.events.subscribe(topic, make_handler(topic))
    return seen


def seed_entities(mod: MemoryKnowledgeModule) -> dict[str, str]:
    """Deterministic entity fixture: Apple + a wire + an exchange."""
    ids: dict[str, str] = {}
    apple, _ = mod.create_entity(
        "company", "Apple Inc.", country="US",
        aliases=["Apple", "AAPL"],
        identifiers=[{"id_type": "ticker", "id_value": "AAPL",
                      "exchange": "NASDAQ", "verified": True}])
    ids["apple"] = apple.entity_id
    nasdaq, _ = mod.create_entity(
        "exchange", "Nasdaq Stock Market", country="US")
    ids["nasdaq"] = nasdaq.entity_id
    wire, _ = mod.create_entity(
        "company", "Wire Service A", country="US")
    ids["wire"] = wire.entity_id
    return ids


def seed_evidence_and_claim(engine: CoreEngine,
                            subject: str) -> tuple[str, str]:
    """Record an authoritative evidence row + verified claim through
    omar_evidence (returns evidence_id, claim_id)."""
    ev = engine.get_service("evidence.registry")
    claims = engine.get_service("claims.registry")
    rec, _ = ev.record(
        evidence_type=EvidenceType.REGULATORY_FILING,
        source_id="sec_edgar",
        payload={"filing_id": "0001-26", "issuer": subject,
                 "period": "FY2025", "metric": "revenue",
                 "value": "400000000000", "subject": subject},
        acquired_at=ts(-30), published_at=ts(-30),
        instrument_id=None,
        subject=subject, metric="revenue", value="400000000000",
        period="FY2025", reporting_period="FY2025", currency="USD")
    claim, _ = claims.create(
        text=f"{subject} revenue 400000000000 FY2025",
        category="fundamental", subject=subject,
        predicate="revenue", value="400000000000", currency="USD",
        period_start="2025-01-01T00:00:00+00:00",
        period_end="2025-12-31T23:59:59+00:00")
    return rec.evidence_id, claim.claim_id


def evidence_ref(evidence_id: str) -> dict[str, str]:
    return {"evidence_id": evidence_id}
