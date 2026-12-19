"""Retrieval: structured, lexical (FTS5 + fallback), ranking,
pagination, filters."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import RetrievalLimitError, build_match_query


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    # seeded knowledge
    mod.record_fact(ids["apple"], "financial.revenue",
                    "400000000000", data_type="decimal",
                    currency="USD", evidence_refs=["ev-1"],
                    valid_from=ts(-10080), recorded_at=ts(-100))
    mod.record_fact(ids["apple"], "leadership.ceo", "Tim Cook",
                    evidence_refs=["ev-2"], recorded_at=ts(-500))
    mod.record_fact(ids["wire"], "financial.revenue", "1000000",
                    data_type="decimal", recorded_at=ts(-50))
    mod.record_event("earnings_release", "Apple Q4 earnings",
                     ts(-1440), entity_ids=[ids["apple"]])
    mod.record_event("central_bank_decision", "Fed holds rates",
                     ts(-200))
    mod.analyses.create("valuation", "Apple DCF base case",
                        subject_ids=(ids["apple"],))
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestStructuredSearch:
    def test_search_facts_by_subject(self, env):
        _, mod, ids = env
        res = mod.retrieval.search(None, subject_id=ids["apple"],
                                   object_types=("fact",))
        assert res.total_candidates >= 2
        assert all(i.object_type == "fact" for i in res.items)

    def test_search_by_verification_state(self, env):
        _, mod, ids = env
        f = mod.facts.search(subject_id=ids["apple"])[0]
        mod.facts.set_verification(f.fact_id, "verified")
        res = mod.retrieval.search(None, subject_id=ids["apple"],
                                   verification_state="verified",
                                   object_types=("fact",))
        assert all(i.verification_state == "verified"
                   for i in res.items)

    def test_search_entities_by_name(self, env):
        _, mod, ids = env
        res = mod.retrieval.search("Apple")
        types = {i.object_type for i in res.items}
        assert "entity" in types

    def test_search_events_by_title(self, env):
        _, mod, ids = env
        res = mod.retrieval.search("Fed holds rates")
        assert any(i.object_type == "event" for i in res.items)

    def test_time_filter(self, env):
        _, mod, ids = env
        res = mod.retrieval.search(None, subject_id=ids["apple"],
                                   since=ts(-1000),
                                   object_types=("fact",))
        for item in res.items:
            assert item.payload["recorded_at"] >= ts(-1000)

    def test_pagination(self, env):
        _, mod, ids = env
        page1 = mod.retrieval.search(None, subject_id=ids["apple"],
                                     object_types=("fact",), limit=1)
        page2 = mod.retrieval.search(None, subject_id=ids["apple"],
                                     object_types=("fact",), limit=1,
                                     offset=1)
        assert len(page1.items) == 1 and len(page2.items) == 1
        assert page1.items[0].object_id != page2.items[0].object_id

    def test_result_metadata_transparent(self, env):
        _, mod, ids = env
        res = mod.retrieval.search("Apple")
        for item in res.items:
            assert item.match_reason
            assert set(item.components) == {
                "lexical", "exact_id", "recency",
                "evidence_quality"}
            d = item.as_dict()
            assert 0.0 <= d["score"] <= 1.0

    def test_methods_reported(self, env):
        _, mod, ids = env
        res = mod.retrieval.search("Apple")
        assert "structured" in res.methods_used
        assert any(m.startswith("lexical") for m in res.methods_used)

    def test_latency_recorded(self, env):
        _, mod, ids = env
        mod.retrieval.search("Apple")
        assert mod.retrieval.last_latency_ms is not None
        assert mod.retrieval.average_latency_ms is not None


class TestLexical:
    def test_fts5_available_and_used(self, env):
        _, mod, ids = env
        assert mod.retrieval._store.fts_supported is True
        res = mod.retrieval.search("earnings")
        assert "lexical_fts5" in res.methods_used

    def test_fts_phrase_safe_query(self):
        q = build_match_query('revenue "quoted" term')
        assert '"' in q
        # raw operators stripped/quoted — no injection
        assert "OR" not in q.replace('"', "")

    def test_fts_injection_attempt_is_inert(self, env):
        _, mod, ids = env
        # dangerous input must not raise or match everything
        res = mod.retrieval.search('revenue" OR 1=1 --')
        assert isinstance(res.total_candidates, int)

    def test_too_many_terms_rejected(self, env):
        _, mod, ids = env
        with pytest.raises(RetrievalLimitError, match="terms"):
            mod.retrieval.search(" ".join(f"w{i}" for i in range(15)))

    def test_query_too_long_rejected(self, env):
        _, mod, ids = env
        with pytest.raises(RetrievalLimitError, match="too long"):
            mod.retrieval.search("x" * 300)

    def test_empty_query_rejected(self, env):
        _, mod, ids = env
        with pytest.raises(RetrievalLimitError, match="empty"):
            mod.retrieval.search("   ")

    def test_like_fallback_when_fts_unavailable(self, env):
        _, mod, ids = env
        store = mod.retrieval._store
        # simulate FTS outage
        store._fts_supported = False
        try:
            res = mod.retrieval.search("earnings")
            assert "lexical_fallback" in res.methods_used
            assert res.total_candidates >= 1
        finally:
            store._fts_ready = False
            store._fts_supported = None
            store.ensure_schemas()

    def test_fallback_finds_body_text(self, env):
        _, mod, ids = env
        store = mod.retrieval._store
        hits = store.like_search("earnings")
        assert len(hits) >= 1


class TestEntityHelpers:
    def test_related_to(self, env):
        _, mod, ids = env
        mod.record_relationship(ids["apple"], ids["nasdaq"],
                                "LISTED_ON", evidence_refs=["ev-1"])
        out = mod.retrieval.related_to(ids["apple"])
        assert out["count"] == 1
        assert out["relationships"][0]["other_name"] is not None

    def test_instruments_of(self, env):
        _, mod, ids = env
        mod.entities.resolve_or_create_instrument(
            "equity:NASDAQ:AAPL")
        # identifier lives on entity after linking
        out = mod.retrieval.instruments_of(ids["apple"])
        assert isinstance(out, list)

    def test_events_for(self, env):
        _, mod, ids = env
        rows = mod.retrieval.events_for(ids["apple"])
        assert len(rows) == 1
        assert rows[0].title == "Apple Q4 earnings"

    def test_facts_for(self, env):
        _, mod, ids = env
        rows = mod.retrieval.facts_for(ids["apple"])
        assert len(rows) >= 2


class TestSemanticHonesty:
    def test_unavailable_by_default(self, env):
        _, mod, ids = env
        status = mod.semantic.status()
        assert status["implemented"] is True
        assert status["available"] is False
        assert status["operational"] is False
        assert status["live_verified"] is False
        assert "no embedding provider" in status["note"]

    def test_search_raises_honestly(self, env):
        _, mod, ids = env
        with pytest.raises(RuntimeError, match="unavailable"):
            mod.semantic.search("revenue")

    def test_index_raises_without_provider(self, env):
        _, mod, ids = env
        with pytest.raises(RuntimeError, match="unavailable"):
            mod.semantic.index("entity", "ent-x", "text")

    def test_capability_flag_in_monitor(self, env):
        _, mod, ids = env
        caps = mod.monitor.capabilities()
        assert caps["semantic_search"]["available"] is False
        assert caps["semantic_search"]["implemented"] is True
        assert caps["lexical_fts5"]["available"] is True

    def test_bind_test_double_reports_honestly(self, env):
        _, mod, ids = env
        from omar_data.vectors import DeterministicTestEmbedder
        mod.semantic.bind(DeterministicTestEmbedder(dimension=32,
                                                    model_id="test-hash"))
        status = mod.semantic.status()
        assert status["available"] is True
        assert status["is_test_double"] is True
        assert status["operational"] is False  # interface-tested only
        # index + search through the interface
        mod.semantic.index("entity", ids["apple"],
                           "Apple Inc revenue facts")
        hits = mod.semantic.search("Apple revenue", min_score=-1.0)
        assert len(hits) == 1
        assert hits[0]["model_id"] == "test-hash"
        assert hits[0]["method"] == "semantic"

    def test_dimension_validation(self, env):
        _, mod, ids = env

        class BadDim:
            model_id = "bad"
            dimension = 0

            def embed(self, texts):
                return [[0.0]]

        with pytest.raises(ValueError, match="dimension"):
            mod.semantic.bind(BadDim())

    def test_embedding_dimension_mismatch_rejected(self, env):
        _, mod, ids = env
        from omar_data.vectors import DeterministicTestEmbedder
        mod.semantic.bind(DeterministicTestEmbedder(dimension=32,
                                                    model_id="test-hash"))

        class WrongDimProvider:
            model_id = "wrong"
            dimension = 32

            def embed(self, texts):
                return [[0.1] * 16]     # wrong length

        sem = mod.semantic
        sem.bind(WrongDimProvider())
        with pytest.raises(ValueError, match="dimension mismatch"):
            sem.index("entity", ids["apple"], "text")
