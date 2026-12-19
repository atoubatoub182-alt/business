"""Context assembly: labels, budgets, contradictions, provenance."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import ContextKind, ContextLabel, label_for


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    # verified fact (via evidence-backed claim)
    ev = engine.get_service("evidence.registry")
    claims = engine.get_service("claims.registry")
    rec, _ = ev.record(
        evidence_type="regulatory_filing", source_id="sec_edgar",
        payload={"filing_id": "f-1", "issuer": ids["apple"],
                 "period": "FY2025", "metric": "revenue",
                 "value": "400000000000", "subject": ids["apple"]},
        acquired_at=ts(-30), published_at=ts(-30),
        subject=ids["apple"], metric="revenue",
        value="400000000000", period="FY2025",
        reporting_period="FY2025", currency="USD")
    claim, _ = claims.create(
        text="revenue 400B", category="fundamental",
        subject=ids["apple"], predicate="revenue",
        value="400000000000", currency="USD",
        period_start="2025-01-01T00:00:00+00:00",
        period_end="2025-12-31T23:59:59+00:00")
    claims.apply_assessment(
        claim.claim_id, status="verified",
        supporting_ids=[rec.evidence_id], contradicting_ids=(),
        confidence={"overall": 0.9})
    f, _ = mod.record_fact(
        ids["apple"], "financial.revenue", "400000000000",
        data_type="decimal", currency="USD",
        evidence_refs=[{"evidence_id": rec.evidence_id}],
        claim_refs=[claim.claim_id],
        verification_state="verified",
        valid_from=ts(-10080), recorded_at=ts(-100))
    # disputed fact
    mod.record_fact(ids["apple"], "financial.debt", "100000000000",
                    data_type="decimal", currency="USD",
                    evidence_refs=[{"evidence_id": "ev-d1"},
                                   {"evidence_id": "ev-d2"}],
                    verification_state="disputed",
                    recorded_at=ts(-60))
    # unverified fact
    mod.record_fact(ids["apple"], "leadership.ceo", "Tim Cook",
                    evidence_refs=[], recorded_at=ts(-500))
    # event + analysis
    mod.record_event("earnings_release", "Apple Q4 earnings",
                     ts(-1440), entity_ids=[ids["apple"]],
                     evidence_refs=[{"evidence_id": "ev-e1"}])
    mod.analyses.create("valuation", "Apple DCF",
                        subject_ids=(ids["apple"],),
                        evaluated_at=ts(-2000))
    mod._fixture_ev_id = rec.evidence_id
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestLabels:
    def test_verified_fact_label(self, env):
        _, mod, ids = env
        f = [x for x in mod.facts.search(subject_id=ids["apple"])
             if x.predicate == "financial.revenue"][0]
        assert label_for(f) is ContextLabel.VERIFIED_FACT

    def test_disputed_label(self, env):
        _, mod, ids = env
        f = [x for x in mod.facts.search(subject_id=ids["apple"])
             if x.predicate == "financial.debt"][0]
        assert label_for(f) is ContextLabel.DISPUTED_INFORMATION

    def test_unverified_label(self, env):
        _, mod, ids = env
        f = [x for x in mod.facts.search(subject_id=ids["apple"])
             if x.predicate == "leadership.ceo"][0]
        assert label_for(f) is ContextLabel.UNVERIFIED_INFORMATION

    def test_ai_hypothesis_label(self, env):
        from omar_memory import KnowledgeDerivation, KnowledgeFact
        f = KnowledgeFact.create("ent-x", "p", "1",
                                 derivation=KnowledgeDerivation(
                                     method="ai_extraction"))
        assert label_for(f) is ContextLabel.AI_HYPOTHESIS

    def test_historical_label_when_expired(self, env):
        from omar_memory import KnowledgeFact
        f = KnowledgeFact.create("ent-x", "p", "1",
                                 valid_to=ts(-1000),
                                 verification_state="supported")
        assert label_for(f, as_of=ts(0)) is \
            ContextLabel.HISTORICAL_OBSERVATION

    def test_inclusion_never_upgrades(self, env):
        """Being in memory/context does not make unverified → verified."""
        _, mod, ids = env
        bundle = mod.context_assembly.assemble(
            "analyze apple debt", entity_ids=[ids["apple"]],
            kind=ContextKind.COMPANY_ANALYSIS)
        for item in bundle.items:
            if item.verification_state == "unverified":
                assert item.label is not ContextLabel.VERIFIED_FACT


class TestAssembly:
    def test_basic_assembly(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "analyze Apple revenue and risk",
            entity_ids=[ids["apple"]])
        assert b.entities
        assert b.entities[0]["entity_id"] == ids["apple"]
        assert len(b.items) >= 1
        assert b.estimated_tokens > 0

    def test_disputed_information_always_included(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "Apple debt situation", entity_ids=[ids["apple"]],
            budget_tokens=60)
        disputed = [i for i in b.items
                    if i.label is ContextLabel.DISPUTED_INFORMATION]
        assert disputed, "disputed facts must survive budget cuts"
        assert b.contradictions

    def test_budget_reports_omissions(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "everything about Apple", entity_ids=[ids["apple"]],
            budget_tokens=60)
        # either everything fits or omissions are reported
        if b.omitted:
            assert b.warnings
            assert any("omitted" in w for w in b.warnings)

    def test_deduplication(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "Apple revenue", entity_ids=[ids["apple"]])
        keys = [(i.object_type, i.object_id) for i in b.items]
        assert len(keys) == len(set(keys))

    def test_missing_information_reported(self, env):
        _, mod, ids = env
        # nasdaq has no facts → gap reported
        b = mod.context_assembly.assemble(
            "nasdaq profile", entity_ids=[ids["nasdaq"]],
            include_analyses=False)
        assert any("no stored facts" in m["what"]
                   for m in b.missing)

    def test_memories_used_recorded(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "Apple revenue", entity_ids=[ids["apple"]])
        assert ids["apple"] in b.memories_used
        for i in b.items:
            assert i.object_id in b.memories_used

    def test_references_preserved(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "Apple revenue", entity_ids=[ids["apple"]])
        verified = [i for i in b.items
                    if i.label is ContextLabel.VERIFIED_FACT]
        assert verified
        assert mod._fixture_ev_id in verified[0].references

    def test_analyses_labelled_as_history(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "Apple valuation history", entity_ids=[ids["apple"]])
        ana = [i for i in b.items if i.object_type == "analysis"]
        if ana:
            assert ana[0].label is ContextLabel.HISTORICAL_OBSERVATION

    def test_events_included(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "Apple earnings events", entity_ids=[ids["apple"]])
        assert any(i.object_type == "event" for i in b.items)

    def test_empty_objective_rejected(self, env):
        from omar_memory import ContextAssemblyError
        _, mod, ids = env
        with pytest.raises(ContextAssemblyError, match="objective"):
            mod.context_assembly.assemble("   ")

    def test_render_deterministic(self, env):
        _, mod, ids = env
        b1 = mod.context_assembly.assemble("Apple",
                                           entity_ids=[ids["apple"]])
        b2 = mod.context_assembly.assemble("Apple",
                                           entity_ids=[ids["apple"]])
        r1, r2 = b1.render(), b2.render()
        # same knowledge → same projection (labels stable)
        assert r1.count("[") == r2.count("[")

    def test_as_dict_json_safe(self, env):
        import json
        _, mod, ids = env
        b = mod.context_assembly.assemble("Apple",
                                          entity_ids=[ids["apple"]])
        json.dumps(b.as_dict())

    def test_event_emitted(self, env):
        from memory_utils import subscribe
        engine, mod, _ = env
        seen = subscribe(engine, ["memory.context_assembled"])
        mod.context_assembly.assemble("Apple")
        assert len(seen) >= 1
        assert seen[0]["schema"] == "memory.v1"


class TestKinds:
    def test_kind_coercion(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "x", kind="risk", entity_ids=[ids["apple"]])
        assert b.kind == "risk"

    def test_research_kind(self, env):
        _, mod, ids = env
        b = mod.context_assembly.assemble(
            "research", kind=ContextKind.RESEARCH,
            entity_ids=[ids["apple"]])
        assert b.kind == "research"
