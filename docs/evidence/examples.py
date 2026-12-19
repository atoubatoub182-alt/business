#!/usr/bin/env python3
"""Runnable Phase 1.5 examples — verified to execute offline.

Run:  python3 docs/evidence/examples.py

Everything uses local SQLite + deterministic fixtures: no network,
no credentials, no AI service.
"""

from __future__ import annotations

import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omar_core import CoreEngine  # noqa: E402
from omar_data import DataInfrastructureModule  # noqa: E402

from omar_evidence import (  # noqa: E402
    ClaimCategory,
    EvidenceTruthModule,
    EvidenceType,
    RelationshipType,
    VerificationStatus,
    report_from_assessment,
)

UTC = timezone.utc
T0 = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def _engine(tmp: Path) -> tuple[CoreEngine, EvidenceTruthModule]:
    cfg = {"modules": {
        "data.infrastructure": {
            "database": {"path": str(tmp / "db.sqlite3")},
            "storage": {"root": str(tmp / "storage")},
            "backup": {"dir": str(tmp / "backups")},
        },
        "evidence.truth": {},
    }}
    engine = CoreEngine(cfg)
    engine.register_module(DataInfrastructureModule())
    mod = EvidenceTruthModule()
    engine.register_module(mod)
    engine.start()
    mod.sources.register(
        "sec_edgar", source_type="regulatory",
        organization="U.S. SEC", official=True, primary=True)
    mod.sources.register(
        "wire_a", source_type="news_provider",
        organization="Wire A", official=False, primary=False)
    mod.sources.register(
        "wire_b", source_type="news_provider",
        organization="Wire B", official=False, primary=False)
    return engine, mod


def example_record_and_revise() -> None:
    """Evidence with append-only revision history."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            rec, written = mod.record_evidence(
                evidence_type=EvidenceType.ECONOMIC_INDICATOR,
                source_id="ecb",
                payload={"indicator": "gdp", "region": "EA",
                         "period": "2026-Q3", "value": "0.4"},
                acquired_at=T0, published_at=T0,
                subject="gdp:EA", metric="gdp", value="0.4",
                period="2026-Q3")
            print(f"  recorded={written} id={rec.evidence_id[:16]}…")
            mod.evidence.revise(
                rec.evidence_id,
                payload={"indicator": "gdp", "region": "EA",
                         "period": "2026-Q3", "value": "0.5"},
                change_summary="official second estimate")
            revs = mod.evidence.revisions(rec.evidence_id)
            print(f"  revisions={len(revs)} "
                  f"original={revs[0]['snapshot']['payload']['value']} "
                  f"current={mod.evidence.get(rec.evidence_id).payload['value']}")
        finally:
            engine.stop()


def example_verification_report() -> None:
    """Authoritative evidence → VERIFIED with a 16-section report."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            mod.record_evidence(
                evidence_type=EvidenceType.REGULATORY_FILING,
                source_id="sec_edgar",
                payload={"filing_id": "0000320193-26-0001",
                         "issuer": "equity:NASDAQ:AAPL",
                         "period": "FY2025",
                         "metric": "net_income",
                         "value": "98000000000",
                         "subject": "equity:NASDAQ:AAPL"},
                acquired_at=T0, published_at=T0,
                instrument_id="equity:NASDAQ:AAPL", currency="USD",
                subject="equity:NASDAQ:AAPL", metric="net_income",
                value="98000000000", period="FY2025",
                reporting_period="FY2025")
            claim, _ = mod.claims.create(
                text="AAPL net income was 98000000000 in FY2025",
                category=ClaimCategory.FUNDAMENTAL,
                subject="equity:NASDAQ:AAPL",
                predicate="net_income",
                value="98000000000", currency="USD",
                period_start="2025-01-01T00:00:00+00:00",
                period_end="2025-12-31T23:59:59+00:00")
            assessment = mod.verify_claim(claim, as_of=T0)
            report = report_from_assessment(assessment)
            print(f"  status={report.status} "
                  f"confidence={report.confidence_overall}")
            print(f"  sections_missing={report.missing_sections()}")
            print(f"  summary: {report.summary()[:120]}…")
        finally:
            engine.stop()


def example_shared_upstream_not_corroboration() -> None:
    """Two reprints of one wire report ≠ two confirmations."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            for s in ("copy_a", "copy_b"):
                mod.sources.register(s, source_type="aggregator")
                mod.dependencies.declare(s, "original_wire",
                                         basis="reprints wire report")
            group = mod.dependencies.assess_group(["copy_a", "copy_b"])
            print(f"  shared_upstream_pairs="
                  f"{group['shared_upstream_pairs']}")
            value, note = mod.dependencies.independence_value(
                ["copy_a", "copy_b"])
            print(f"  independence_value={value} ({note[:60]}…)")
        finally:
            engine.stop()


def example_contradiction_preserved() -> None:
    """Comparable disagreement opens a conflict; history preserved."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            def market(src, close):
                return mod.record_evidence(
                    evidence_type=EvidenceType.MARKET_OBSERVATION,
                    source_id=src,
                    payload={"close": close,
                             "ts": "2026-12-17T21:00:00+00:00",
                             "interval": "1d", "adjusted": False},
                    acquired_at=T0, published_at=T0,
                    instrument_id="equity:NASDAQ:AAPL",
                    currency="USD", subject="equity:NASDAQ:AAPL",
                    metric="close", value=close, period="2026-12-17",
                    reporting_period="2026-12-17")[0]

            market("wire_a", "100.00")
            b = market("wire_b", "92.00")
            conflicts = mod.conflicts.detect_for_evidence(b)
            conf = conflicts[0]
            print(f"  conflict={conf.category.value} "
                  f"severity={conf.severity.value} "
                  f"state={conf.state.value}")
            mod.resolver.transition(conf.conflict_id, "under_review")
            done = mod.resolver.resolve(
                conf.conflict_id,
                explanation="wire B issued a correction",
                evidence_ids=[b.evidence_id])
            values = [e["value"] for e in done.competing_evidence]
            print(f"  resolved state={done.state.value} "
                  f"values_preserved={values} "
                  f"history={len(done.history)}")
        finally:
            engine.stop()


def example_no_lookahead() -> None:
    """Historical assessment cannot see future publications."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            mod.record_evidence(
                evidence_type=EvidenceType.MARKET_OBSERVATION,
                source_id="wire_a",
                payload={"close": "100.00",
                         "ts": "2026-12-17T21:00:00+00:00",
                         "interval": "1d", "adjusted": False},
                acquired_at=T0, published_at=T0,
                instrument_id="equity:NASDAQ:AAPL", currency="USD",
                subject="equity:NASDAQ:AAPL", metric="close",
                value="100.00", period="2026-12-17",
                reporting_period="2026-12-17")
            future = T0.replace(day=25)
            mod.record_evidence(
                evidence_type=EvidenceType.MARKET_OBSERVATION,
                source_id="wire_b",
                payload={"close": "70.00",
                         "ts": "2026-12-18T21:00:00+00:00",
                         "interval": "1d", "adjusted": False},
                acquired_at=future, published_at=future,
                instrument_id="equity:NASDAQ:AAPL", currency="USD",
                subject="equity:NASDAQ:AAPL", metric="close",
                value="70.00", period="2026-12-18",
                reporting_period="2026-12-18")
            claim, _ = mod.claims.create(
                text="AAPL closed at 100 on 2026-12-17",
                category=ClaimCategory.MARKET_DATA,
                subject="equity:NASDAQ:AAPL",
                predicate="close", value="100.00", currency="USD",
                period_start="2026-12-17T00:00:00+00:00",
                period_end="2026-12-17T23:59:59+00:00")
            hist = mod.temporal.historical_assess(claim, T0)
            now = mod.temporal.historical_assess(
                claim, future.replace(hour=23))
            print(f"  as_of T0   → {hist.status.value}")
            print(f"  as_of T0+7 → {now.status.value} "
                  f"(contradicting={len(now.contradicting_ids)})")
        finally:
            engine.stop()


def example_graph_and_ai_boundaries() -> None:
    """Evidence chain retrieval + AI extraction provenance."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            rec, _ = mod.record_evidence(
                evidence_type=EvidenceType.NEWS_METADATA,
                source_id="wire_a",
                payload={"headline": "Company raises guidance"},
                acquired_at=T0, published_at=T0,
                subject="equity:NASDAQ:AAPL",
                metric="headline", value="guidance",
                period="2026-12-18")
            claim, _ = mod.claims.create(
                text="Company raised guidance",
                category=ClaimCategory.NEWS,
                subject="equity:NASDAQ:AAPL",
                predicate="guidance")
            mod.graph.link(rec.evidence_id, claim.claim_id,
                           RelationshipType.SUPPORTS)
            chain = mod.graph.chain_for_claim(claim.claim_id)
            print(f"  chain evidence={chain['evidence_chain']}")
            print(f"  integrity={mod.graph.integrity_check()['ok']}")
            # AI bridge without a service: honest unavailability
            result = mod.bridge.extract_claims([rec.evidence_id])
            print(f"  ai_available={result.ai_available} "
                  f"reason={result.reason[:50]}…")
            # with a fake service: full provenance, reviewed=false
            mod.bridge.bind(
                lambda p: '{"claims": [{"text": "t", "category": '
                          '"news", "subject": "s", '
                          '"predicate": "p"}]}',
                provider_id="fake", model_id="demo")
            res2 = mod.bridge.extract_claims([rec.evidence_id])
            meta = res2.claims[0].extraction
            print(f"  extraction model={meta['model_id']} "
                  f"reviewed={meta['reviewed']} "
                  f"validation_valid={meta['validation']['valid']}")
        finally:
            engine.stop()


def example_status_honesty() -> None:
    """Nothing claims verification it does not have."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        try:
            claim, _ = mod.claims.create(
                text="unbacked assertion",
                category=ClaimCategory.PROVENANCE,
                subject="mystery", predicate="truth")
            a = mod.verify_claim(claim, as_of=T0)
            print(f"  no evidence → {a.status.value} "
                  f"(needed={len(a.needed)})")
            assert a.status is VerificationStatus.INSUFFICIENT_EVIDENCE
            rep = mod.status_report()
            print(f"  claims_by_status={rep['claims_by_status']} "
                  f"ai_available={rep['ai_available']}")
        finally:
            engine.stop()


EXAMPLES = [
    ("record + append-only revise", example_record_and_revise),
    ("verification report (16 sections)", example_verification_report),
    ("shared upstream ≠ corroboration",
     example_shared_upstream_not_corroboration),
    ("conflict preserved through resolution",
     example_contradiction_preserved),
    ("no look-ahead in history", example_no_lookahead),
    ("graph chain + AI boundaries", example_graph_and_ai_boundaries),
    ("honest status without evidence", example_status_honesty),
]


def main() -> int:
    print(f"AI OMAR Ω — Phase 1.5 evidence examples "
          f"({len(EXAMPLES)} demos, offline)")
    for name, fn in EXAMPLES:
        print(f"\n== {name} ==")
        fn()
    print("\nALL EXAMPLES OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
