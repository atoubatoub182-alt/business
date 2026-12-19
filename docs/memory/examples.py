#!/usr/bin/env python3
"""Runnable Phase 1.6 examples — verified to execute offline.

Run:  python3 docs/memory/examples.py

Everything uses local SQLite under a temp dir + deterministic
fixtures: no network, no credentials, no AI service, no embedding
provider (example 12 demonstrates exactly that).
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omar_core import CoreEngine                    # noqa: E402
from omar_data import DataInfrastructureModule      # noqa: E402
from omar_evidence import EvidenceTruthModule       # noqa: E402
from omar_memory import (                           # noqa: E402
    ContextLabel,
    label_for,
)

FIXED_TS = "2026-12-18T12:00:00+00:00"   # fixed clock for reproducibility


def _engine(tmp: Path) -> tuple[CoreEngine, object]:
    cfg = {"modules": {
        "data.infrastructure": {
            "database": {"path": str(tmp / "db.sqlite3")},
            "storage": {"root": str(tmp / "storage")},
            "backup": {"dir": str(tmp / "backups")},
        },
        "evidence.truth": {},
        "memory.knowledge": {},
    }}
    engine = CoreEngine(cfg)
    engine.register_module(DataInfrastructureModule())
    engine.register_module(EvidenceTruthModule())
    from omar_memory import MemoryKnowledgeModule
    mem = MemoryKnowledgeModule()
    engine.register_module(mem)
    engine.start()
    return engine, mem


def _evidence(engine: CoreEngine, subject: str, payload: dict) -> str:
    reg = engine.get_service("evidence.registry")
    rec, _ = reg.record(
        evidence_type="regulatory_filing", source_id="sec_edgar",
        payload=payload, acquired_at=FIXED_TS, subject=subject)
    return rec.evidence_id


def example_company_entity() -> None:
    """1 — canonical company entity with aliases + verified ticker."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        ent, created = mod.create_entity(
            "company", "NVIDIA Corporation", country="US",
            aliases=["NVIDIA", "NVDA"],
            identifiers=[{"id_type": "ticker", "id_value": "NVDA",
                          "exchange": "NASDAQ", "verified": True}])
        print(f"   entity {ent.entity_id} created={created} "
              f"norm={ent.norm_name!r} state={ent.identity_state.value}")
        assert created and ent.norm_name == "nvidia"
        # idempotent: identical identity returns the same entity
        again, created2 = mod.create_entity(
            "company", "NVIDIA Corporation", country="US")
        assert created2 is False and again.entity_id == ent.entity_id
        engine.stop()
    print("   OK — canonical, idempotent, verified identifier stored")


def example_instrument_link() -> None:
    """2 — instrument identity reused from omar_acquire + LISTED_ON."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        ent, _ = mod.create_entity("company", "NVIDIA Corporation",
                                   country="US")
        inst, _ = mod.entities.resolve_or_create_instrument(
            "equity:NASDAQ:NVDA")
        rel, created = mod.record_relationship(
            ent.entity_id, inst.entity_id, "LISTED_ON",
            evidence_refs=[{"evidence_id": "ev-x"}])
        print(f"   instrument {inst.entity_id} "
              f"edge={rel.rel_id} created={created}")
        assert inst.entity_id.startswith("ent-")
        assert rel.rel_type == "LISTED_ON"
        engine.stop()
    print("   OK — acquire-style identifier, evidence-backed edge")


def example_evidence_backed_fact() -> None:
    """3 — fact linked to evidence + verified claim."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        ent, _ = mod.create_entity("company", "NVIDIA Corporation",
                                   country="US")
        ev_id = _evidence(engine, ent.entity_id,
                          {"filing_id": "f-1", "metric": "revenue",
                           "value": "130500000000"})
        claims = engine.get_service("claims.registry")
        claim, _ = claims.create(
            text="revenue 130.5B", category="fundamental",
            subject=ent.entity_id, predicate="financial.revenue",
            value="130500000000", currency="USD")
        claims.apply_assessment(
            claim.claim_id, status="verified",
            supporting_ids=[ev_id], contradicting_ids=(),
            confidence={"overall": 0.9})
        fact, _ = mod.record_fact(
            ent.entity_id, "financial.revenue", "130500000000",
            data_type="decimal", currency="USD",
            evidence_refs=[{"evidence_id": ev_id}],
            claim_refs=[claim.claim_id],
            verification_state="verified",
            recorded_at=FIXED_TS)
        print(f"   fact {fact.fact_id} refs={len(fact.evidence_refs)} "
              f"label={label_for(fact).value}")
        assert label_for(fact) is ContextLabel.VERIFIED_FACT
        engine.stop()
    print("   OK — evidence-linked, honestly labelled VERIFIED FACT")


def example_relationship() -> None:
    """4 — significant relationship requires evidence; validity kept."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        a, _ = mod.create_entity("company", "Parent Holdings",
                                 country="US")
        b, _ = mod.create_entity("company", "Sub Corp", country="US")
        rel, _ = mod.record_relationship(
            a.entity_id, b.entity_id, "SUBSIDIARY_OF",
            valid_from=FIXED_TS, evidence_refs=[{"evidence_id":
                                                 "ev-sub"}])
        print(f"   {a.canonical_name} --{rel.rel_type}--> "
              f"{b.canonical_name} valid_from={rel.valid_from}")
        # no evidence → rejected for significant types
        try:
            mod.record_relationship(a.entity_id, b.entity_id, "OWNS")
            raise SystemExit("expected evidence requirement")
        except Exception as exc:  # noqa: BLE001
            print(f"   without evidence → {type(exc).__name__}")
        engine.stop()
    print("   OK — evidence required, validity window stored")


def example_event_ingest() -> None:
    """5 — event recorded once; re-ingest deduplicates."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        ent, _ = mod.create_entity("company", "NVIDIA Corporation",
                                   country="US")
        ev, _ = mod.record_event(
            "earnings_release", "NVDA Q3 FY2026 earnings",
            "2026-11-19T21:00:00+00:00",
            entity_ids=[ent.entity_id])
        r1 = mod.ingest_knowledge({
            "kind": "event", "event_type": "earnings_release",
            "title": "NVDA Q3 FY2026 earnings",
            "occurred_at": "2026-11-19T21:00:00+00:00",
            "dedup_key": "nvda-q3-fy2026",
            "entity_ids": [ent.entity_id]})
        r2 = mod.ingest_knowledge({
            "kind": "event", "event_type": "earnings_release",
            "title": "NVDA Q3 FY2026 earnings",
            "occurred_at": "2026-11-19T21:00:00+00:00",
            "dedup_key": "nvda-q3-fy2026",
            "entity_ids": [ent.entity_id]})
        print(f"   event {ev.event_id} | re-ingest: "
              f"acc={r2.accepted} dup={r2.duplicates}")
        assert r1.accepted >= 0 and r2.duplicates == 1
        engine.stop()
    print("   OK — dedup_key prevents duplicate events")


def example_fact_revision() -> None:
    """6 — revision never deletes the old value."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        ent, _ = mod.create_entity("company", "NVIDIA Corporation",
                                   country="US")
        fact, _ = mod.record_fact(
            ent.entity_id, "financial.pe_ratio", "45.0",
            data_type="decimal", recorded_at=FIXED_TS)
        revised = mod.revise_fact(
            fact.fact_id, value="52.0",
            recorded_at="2026-12-18T13:00:00+00:00",
            note="post-earnings re-rating")
        revs = mod.revisions_of("fact", fact.fact_id)
        old_value = revs[0]["snapshot"]["object_value"]
        belief = mod.fact_as_of(fact.fact_id, FIXED_TS)
        print(f"   current={revised.object_value} "
              f"old snapshot={old_value} "
              f"belief@FIXED={belief['object_value']}")
        assert revised.object_value == "52.0"
        assert old_value == "45.0"           # history intact
        assert belief["object_value"] == "45.0"  # before revision
        engine.stop()
    print("   OK — append-only revisions, old value reconstructable")


def example_ambiguous_entity() -> None:
    """7 — same name in two countries → AMBIGUOUS, no auto-merge."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        mod.create_entity("company", "Apex Global", country="US")
        mod.create_entity("company", "Apex Global", country="GB")
        result = mod.resolve_entity("Apex Global",
                                    entity_type="company")
        print(f"   state={result.state.value} "
              f"method={result.method.value} "
              f"candidates={len(result.candidates)}")
        assert result.state.value == "ambiguous"
        assert len(result.candidates) == 2
        engine.stop()
    print("   OK — ambiguity surfaced for review, never guessed")


def example_company_retrieval() -> None:
    """8 — structured + lexical retrieval with transparent ranking."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        ent, _ = mod.create_entity("company", "NVIDIA Corporation",
                                   country="US")
        mod.record_fact(ent.entity_id, "financial.revenue",
                        "130500000000", data_type="decimal",
                        evidence_refs=[{"evidence_id": "ev-1"}],
                        recorded_at=FIXED_TS)
        res = mod.retrieval.search("NVIDIA revenue",
                                   subject_id=ent.entity_id)
        print(f"   methods={res.methods_used} "
              f"candidates={res.total_candidates}")
        for item in res.items[:3]:
            print(f"     - {item.object_type} score={item.score:.3f} "
                  f"reason={item.match_reason} "
                  f"components={item.components}")
        assert res.methods_used[0] == "structured"
        assert any(m.startswith("lexical") for m in res.methods_used)
        engine.stop()
    print("   OK — every score component is visible (no black box)")


def example_research_context() -> None:
    """9 — research context with labels + budgets + used ids."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        ent, _ = mod.create_entity("company", "NVIDIA Corporation",
                                   country="US")
        mod.record_fact(ent.entity_id, "financial.revenue",
                        "130500000000", data_type="decimal",
                        evidence_refs=[{"evidence_id": "ev-1"}],
                        verification_state="verified",
                        recorded_at=FIXED_TS)
        mod.record_fact(ent.entity_id, "financial.debt",
                        "8500000000", data_type="decimal",
                        evidence_refs=[{"evidence_id": "ev-2"},
                                       {"evidence_id": "ev-3"}],
                        verification_state="disputed",
                        recorded_at=FIXED_TS)
        bundle = mod.assemble_context(
            "research NVIDIA fundamentals and risk",
            entity_ids=[ent.entity_id], kind="research",
            budget_tokens=800)
        labels = sorted({i.label.value for i in bundle.items})
        print(f"   items={len(bundle.items)} labels={labels} "
              f"tokens≈{bundle.estimated_tokens}")
        print(f"   contradictions={len(bundle.contradictions)} "
              f"used={len(bundle.memories_used)} ids")
        assert any(i.label is ContextLabel.DISPUTED_INFORMATION
                   for i in bundle.items)
        assert all(i.object_id in bundle.memories_used
                   for i in bundle.items)
        engine.stop()
    print("   OK — disputes preserved, exact memory usage recorded")


def example_historical_reconstruction() -> None:
    """10 — as-of queries + snapshots without look-ahead."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        ent, _ = mod.create_entity("company", "NVIDIA Corporation",
                                   country="US")
        f, _ = mod.record_fact(
            ent.entity_id, "financial.pe_ratio", "45.0",
            data_type="decimal", recorded_at=FIXED_TS)
        mod.revise_fact(f.fact_id, value="52.0",
                        recorded_at="2026-12-18T13:00:00+00:00")
        early = mod.fact_as_of(f.fact_id, FIXED_TS)
        late = mod.fact_as_of(
            f.fact_id, "2026-12-18T14:00:00+00:00")
        snap, created = mod.create_snapshot(
            scope="entity", subject=ent.entity_id, at=FIXED_TS)
        rows = mod.temporal.facts_as_of(
            ent.entity_id, at="2026-12-18T14:00:00+00:00")
        print(f"   belief@12:00={early['object_value']} "
              f"belief@14:00={late['object_value']} "
              f"snapshot={snap.snapshot_id[:16]}… "
              f"rows@14:00={len(rows)}")
        assert early["object_value"] == "45.0"
        assert late["object_value"] == "52.0"
        # look-ahead guard: instant before recording is refused
        try:
            mod.fact_as_of(f.fact_id, "2026-12-18T11:00:00+00:00")
            raise SystemExit("expected look-ahead refusal")
        except Exception:  # noqa: BLE001
            print("   look-ahead at 11:00 → refused (no leakage)")
        engine.stop()
    print("   OK — valid vs system time, deterministic snapshots")


def example_disputed_fact_preserved() -> None:
    """11 — contradiction survives updates and cleanup."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        ent, _ = mod.create_entity("company", "NVIDIA Corporation",
                                   country="US")
        original, _ = mod.record_fact(
            ent.entity_id, "financial.debt", "8500000000",
            data_type="decimal",
            evidence_refs=[{"evidence_id": "ev-1"}],
            verification_state="verified", recorded_at=FIXED_TS)
        # contradictory new evidence → separate disputed fact
        from omar_memory import KnowledgeFact
        # an unevidenced contradicting claim (e.g. an unattributed
        # wire) — must be recorded as disputed, never merged
        incoming = KnowledgeFact.create(
            ent.entity_id, "financial.debt", "9100000000",
            data_type="decimal",
            recorded_at="2026-12-18T13:00:00+00:00")
        result = mod.update_knowledge(incoming)
        rows = mod.facts.search(subject_id=ent.entity_id,
                                predicate="financial.debt")
        disputed = [r for r in rows
                    if r.verification_state == "disputed"]
        decision = getattr(result.decision, "value",
                           result.decision)
        print(f"   decision={decision} "
              f"facts={len(rows)} disputed={len(disputed)}")
        assert decision == "contradict"
        assert len(rows) == 2 and len(disputed) == 1
        # original untouched
        assert mod.facts.get(original.fact_id).object_value == \
            "8500000000"
        # cleanup cannot remove it
        mod.execute_cleanup("permanent", dry_run=False)
        mod.execute_cleanup("durable", dry_run=False)
        after = mod.facts.search(subject_id=ent.entity_id,
                                 predicate="financial.debt")
        assert len(after) == 2
        print("   after cleanup: both facts still present")
        engine.stop()
    print("   OK — disputed knowledge never auto-removed")


def example_semantic_unavailable() -> None:
    """12 — semantic search reports unavailability honestly."""
    with tempfile.TemporaryDirectory() as d:
        engine, mod = _engine(Path(d))
        status = mod.semantic.status()
        print(f"   semantic status: implemented="
              f"{status['implemented']} available="
              f"{status['available']} operational="
              f"{status['operational']} note="
              f"{status['note']!r}")
        assert status["implemented"] is True
        assert status["available"] is False
        # searching without a provider fails loudly
        try:
            mod.semantic.search("revenue")
            raise SystemExit("expected unavailable failure")
        except RuntimeError as exc:
            print(f"   search → RuntimeError: {exc}")
        # retrieval still works, labelled with real methods
        ent, _ = mod.create_entity("company", "NVIDIA Corporation",
                                   country="US")
        res = mod.retrieval.search("revenue")
        print(f"   retrieval methods_used={res.methods_used}")
        assert not any("semantic" in m for m in res.methods_used)
        # capability flags keep the states distinct
        caps = mod.monitor.capabilities()["semantic_search"]
        print(f"   capabilities: implemented={caps['implemented']} "
              f"available={caps['available']} "
              f"live_verified={caps['live_verified']}")
        engine.stop()
    print("   OK — unavailable is reported, never faked")


EXAMPLES = [
    ("company entity", example_company_entity),
    ("instrument link", example_instrument_link),
    ("evidence-backed fact", example_evidence_backed_fact),
    ("relationship", example_relationship),
    ("event ingest", example_event_ingest),
    ("fact revision", example_fact_revision),
    ("ambiguous entity", example_ambiguous_entity),
    ("company retrieval", example_company_retrieval),
    ("research context", example_research_context),
    ("historical reconstruction", example_historical_reconstruction),
    ("disputed fact preserved", example_disputed_fact_preserved),
    ("semantic unavailable", example_semantic_unavailable),
]


def main() -> int:
    print(f"omar_memory examples ({len(EXAMPLES)} demos, offline)")
    for name, fn in EXAMPLES:
        print(f"\n== {name} ==")
        fn()
    print("\nALL EXAMPLES OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
