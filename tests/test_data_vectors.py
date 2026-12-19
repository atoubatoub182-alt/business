"""Groups 14+15+16: Vector storage, similarity search, dimension
validation — plus the no-invented-embeddings contract."""

from __future__ import annotations

import pytest

from data_utils import make_engine, memory_engine
from omar_data import (
    DataLimitError,
    DataValidationError,
    DeterministicTestEmbedder,
    EmbeddingsUnavailableError,
    NoEmbeddingProvider,
    SqliteVectorStore,
    VectorDimensionError,
    VectorError,
    VectorRecord,
    cosine_similarity,
    dot_product,
)
from omar_data.vectors import embed_into_store


def rec(rid: str, vec, ns: str = "finance", **meta) -> VectorRecord:
    # pass non-sequences through untouched so the STORE validates them
    v = tuple(vec) if isinstance(vec, (list, tuple)) else vec
    return VectorRecord(id=rid, namespace=ns, vector=v, metadata=meta)


@pytest.fixture()
def store(tmp_path):
    eng = make_engine(tmp_path)
    s = SqliteVectorStore(eng, dimension=3)
    yield s
    eng.close()


class TestVectorStorage:
    def test_upsert_and_get(self, store):
        store.upsert(rec("v1", [1.0, 0.0, 0.0], tag="a"))
        got = store.get("finance", "v1")
        assert got is not None
        assert got.dimension == 3
        assert got.metadata["tag"] == "a"
        assert got.vector[0] == pytest.approx(1.0)

    def test_upsert_replaces_existing(self, store):
        store.upsert(rec("v1", [1.0, 0.0, 0.0]))
        store.upsert(rec("v1", [0.0, 1.0, 0.0], tag="new"))
        got = store.get("finance", "v1")
        assert got.vector[1] == pytest.approx(1.0)
        assert got.metadata["tag"] == "new"
        assert store.count() == 1

    def test_upsert_batch(self, store):
        out = store.upsert_batch(
            [rec(f"v{i}", [float(i), 0.0, 1.0]) for i in range(20)]
        )
        assert len(out) == 20
        assert store.count() == 20

    def test_upsert_batch_empty(self, store):
        assert store.upsert_batch([]) == []

    def test_get_missing_returns_none(self, store):
        assert store.get("finance", "ghost") is None

    def test_delete(self, store):
        store.upsert(rec("v1", [1.0, 0.0, 0.0]))
        assert store.delete("finance", "v1") is True
        assert store.delete("finance", "v1") is False
        assert store.get("finance", "v1") is None

    def test_delete_namespace(self, store):
        store.upsert(rec("v1", [1.0, 0.0, 0.0]))
        store.upsert(rec("v2", [0.0, 1.0, 0.0]))
        store.upsert(rec("v3", [0.0, 0.0, 1.0], ns="ops"))
        assert store.delete_namespace("finance") == 2
        assert store.count() == 1
        assert store.namespaces() == ("ops",)

    def test_count_and_namespaces(self, store):
        assert store.count() == 0
        store.upsert(rec("a", [1.0, 0.0, 0.0]))
        store.upsert(rec("b", [0.0, 1.0, 0.0], ns="ops"))
        assert store.count() == 2
        assert store.count("ops") == 1
        assert store.namespaces() == ("finance", "ops")

    def test_namespace_isolation(self, store):
        store.upsert(rec("shared", [1.0, 0.0, 0.0], ns="finance"))
        store.upsert(rec("shared", [0.0, 1.0, 0.0], ns="ops"))
        assert store.get("finance", "shared").vector[0] == pytest.approx(1.0)
        assert store.get("ops", "shared").vector[1] == pytest.approx(1.0)
        # search in finance never returns ops rows
        matches = store.search([1.0, 0.0, 0.0], namespace="finance")
        assert [m.record.id for m in matches] == ["shared"]
        assert all(m.record.namespace == "finance" for m in matches)

    def test_invalid_namespace_rejected(self, store):
        from omar_data import NamespaceError

        with pytest.raises(NamespaceError):
            store.upsert(rec("x", [1.0, 0.0, 0.0], ns="BAD"))
        with pytest.raises(NamespaceError):
            store.search([1.0, 0.0, 0.0], namespace="BAD")

    def test_empty_id_rejected(self, store):
        with pytest.raises(DataValidationError):
            store.upsert(rec("", [1.0, 0.0, 0.0]))

    def test_persistence_across_reopen(self, tmp_path):
        from data_utils import make_engine as mk

        eng = mk(tmp_path)
        s = SqliteVectorStore(eng, dimension=3)
        s.upsert(rec("keep", [0.5, 0.5, 0.5], tag="persisted"))
        eng.close()
        eng2 = mk(tmp_path)
        s2 = SqliteVectorStore(eng2, dimension=3)
        got = s2.get("finance", "keep")
        assert got is not None
        assert got.metadata["tag"] == "persisted"
        assert got.vector[0] == pytest.approx(0.5, abs=1e-6)
        eng2.close()

    def test_list_namespace(self, store):
        store.upsert_batch(
            [rec(f"v{i:02d}", [float(i), 0.0, 0.0]) for i in range(15)]
        )
        page = store.list_namespace("finance", limit=10, offset=10)
        assert [r.id for r in page] == ["v10", "v11", "v12", "v13", "v14"]

    def test_metadata_operators(self, store):
        store.upsert(rec("a", [1.0, 0.0, 0.0], score=5, tier="x"))
        store.upsert(rec("b", [1.0, 0.0, 0.0], score=9, tier="y"))
        store.upsert(rec("c", [1.0, 0.0, 0.0], score=1, tier="x"))
        m = store.search(
            [1.0, 0.0, 0.0], namespace="finance",
            filters={"score": {"$gte": 5}},
        )
        assert {x.record.id for x in m} == {"a", "b"}
        m = store.search(
            [1.0, 0.0, 0.0], namespace="finance",
            filters={"tier": "x"},
        )
        assert {x.record.id for x in m} == {"a", "c"}
        m = store.search(
            [1.0, 0.0, 0.0], namespace="finance",
            filters={"score": {"$in": [1, 9]}},
        )
        assert {x.record.id for x in m} == {"b", "c"}
        m = store.search(
            [1.0, 0.0, 0.0], namespace="finance",
            filters={"tier": "x", "score": {"$lte": 3}},
        )
        assert {x.record.id for x in m} == {"c"}

    def test_unknown_metadata_operator_rejected(self, store):
        store.upsert(rec("a", [1.0, 0.0, 0.0], score=1))
        with pytest.raises(DataValidationError):
            store.search(
                [1.0, 0.0, 0.0], namespace="finance",
                filters={"score": {"$regex": ".*"}},
            )


class TestSimilaritySearch:
    def test_cosine_perfect_match_ranks_first(self, store):
        store.upsert(rec("exact", [1.0, 0.0, 0.0]))
        store.upsert(rec("close", [0.9, 0.1, 0.0]))
        store.upsert(rec("far", [0.0, 1.0, 0.0]))
        m = store.search([1.0, 0.0, 0.0], namespace="finance", k=3)
        assert [x.record.id for x in m] == ["exact", "close", "far"]
        assert m[0].score == pytest.approx(1.0)
        assert m[2].score == pytest.approx(0.0)

    def test_top_k_limits_results(self, store):
        store.upsert_batch(
            [rec(f"v{i}", [1.0, float(i), 0.0]) for i in range(10)]
        )
        m = store.search([1.0, 0.0, 0.0], namespace="finance", k=4)
        assert len(m) == 4

    def test_dot_metric(self, store):
        store.upsert(rec("big", [10.0, 0.0, 0.0]))
        store.upsert(rec("small", [1.0, 0.0, 0.0]))
        m = store.search(
            [1.0, 0.0, 0.0], namespace="finance", metric="dot"
        )
        assert m[0].record.id == "big"
        assert m[0].score == pytest.approx(10.0)

    def test_min_score_filter(self, store):
        store.upsert(rec("good", [1.0, 0.0, 0.0]))
        store.upsert(rec("bad", [0.0, 1.0, 0.0]))
        m = store.search(
            [1.0, 0.0, 0.0], namespace="finance", min_score=0.5
        )
        assert [x.record.id for x in m] == ["good"]

    def test_deterministic_ordering_on_ties(self, store):
        """Equal scores always return id-ascending order."""
        vec = [0.6, 0.8, 0.0]
        store.upsert(rec("zeta", vec))
        store.upsert(rec("alpha", vec))
        store.upsert(rec("mid", vec))
        order1 = [
            m.record.id
            for m in store.search(vec, namespace="finance", k=3)
        ]
        order2 = [
            m.record.id
            for m in store.search(vec, namespace="finance", k=3)
        ]
        assert order1 == ["alpha", "mid", "zeta"]
        assert order1 == order2

    def test_empty_store_returns_empty(self, store):
        assert store.search([1.0, 0.0, 0.0], namespace="finance") == []

    def test_unknown_metric_rejected(self, store):
        store.upsert(rec("a", [1.0, 0.0, 0.0]))
        with pytest.raises(DataValidationError):
            store.search(
                [1.0, 0.0, 0.0], namespace="finance", metric="euclidean"
            )

    def test_invalid_k_rejected(self, store):
        with pytest.raises(DataValidationError):
            store.search([1.0, 0.0, 0.0], namespace="finance", k=0)

    def test_search_matches_math_helpers(self, store):
        q = [1.0, 2.0, 3.0]
        v = [4.0, 5.0, 6.0]
        store.upsert(rec("m", v))
        m = store.search(q, namespace="finance")[0]
        assert m.score == pytest.approx(cosine_similarity(q, v))

    def test_math_helpers_dimension_guard(self):
        with pytest.raises(VectorDimensionError):
            cosine_similarity([1.0], [1.0, 2.0])
        with pytest.raises(VectorDimensionError):
            dot_product([1.0], [1.0, 2.0])

    def test_zero_vector_cosine_is_zero(self):
        assert cosine_similarity([0.0, 0.0], [1.0, 2.0]) == 0.0

    def test_dot_product_values(self):
        assert dot_product([1, 2, 3], [4, 5, 6]) == pytest.approx(32)


class TestDimensionValidation:
    def test_store_dimension_set_from_first_record(self, tmp_path):
        eng = memory_engine()
        s = SqliteVectorStore(eng)  # no preset dimension
        assert s.dimension is None
        s.upsert(rec("a", [1.0, 2.0, 3.0, 4.0]))
        assert s.dimension == 4
        eng.close()

    def test_mismatched_dimension_rejected_on_write(self, store):
        with pytest.raises(VectorDimensionError) as exc:
            store.upsert(rec("bad", [1.0, 0.0]))
        assert exc.value.context["expected"] == 3
        assert exc.value.context["got"] == 2

    def test_mismatched_query_dimension_rejected(self, store):
        store.upsert(rec("a", [1.0, 0.0, 0.0]))
        with pytest.raises(VectorDimensionError):
            store.search([1.0, 0.0], namespace="finance")

    def test_query_dimension_checked_even_on_empty_store(self, tmp_path):
        eng = memory_engine()
        s = SqliteVectorStore(eng, dimension=4)
        with pytest.raises(VectorDimensionError):
            s.search([1.0, 0.0, 0.0], namespace="finance")
        eng.close()

    def test_empty_vector_rejected(self, store):
        with pytest.raises(DataValidationError):
            store.upsert(rec("empty", []))

    def test_nan_inf_rejected(self, store):
        with pytest.raises(DataValidationError):
            store.upsert(rec("nan", [float("nan"), 0.0, 0.0]))
        with pytest.raises(DataValidationError):
            store.upsert(rec("inf", [float("inf"), 0.0, 0.0]))

    def test_non_numeric_rejected(self, store):
        with pytest.raises(DataValidationError):
            store.upsert(rec("str", ["1.0", 0.0, 0.0]))  # type: ignore[list-item]
        with pytest.raises(DataValidationError):
            store.upsert(rec("bool", [True, 0.0, 0.0]))

    def test_non_sequence_rejected(self, store):
        with pytest.raises(DataValidationError):
            store.upsert(rec("scalar", 1.0))  # type: ignore[arg-type]

    def test_max_dimension_limit(self, tmp_path):
        eng = memory_engine()
        s = SqliteVectorStore(eng, max_dimension=8)
        s.upsert(rec("ok", [0.1] * 8))
        with pytest.raises(DataLimitError):
            s.upsert(rec("too-big", [0.1] * 9))
        eng.close()

    def test_invalid_store_dimension_config(self):
        from omar_data import SqliteEngine

        eng = memory_engine()
        with pytest.raises(DataValidationError):
            SqliteVectorStore(eng, dimension=0)
        eng.close()

    def test_stored_blob_corruption_detected(self, store):
        store.upsert(rec("a", [1.0, 2.0, 3.0]))
        # corrupt the blob in-place
        eng = store._engine
        eng.execute(
            "UPDATE _data_vectors SET vector = x'00' "
            "WHERE id = 'a'"
        )
        with pytest.raises(VectorError):
            store.get("finance", "a")


class TestEmbeddingContract:
    def test_no_provider_raises_explicitly(self):
        p = NoEmbeddingProvider()
        with pytest.raises(EmbeddingsUnavailableError) as exc:
            p.embed(["some text"])
        assert exc.value.code == "EMBEDDINGS_UNAVAILABLE"
        assert "never" in str(exc.value) or "not" in str(exc.value)

    def test_embed_into_store_requires_provider(self, store):
        with pytest.raises(EmbeddingsUnavailableError):
            embed_into_store(
                NoEmbeddingProvider(),
                store,
                "finance",
                [("id1", "hello", {})],
            )

    def test_test_embedder_is_deterministic(self):
        """DeterministicTestEmbedder: TEST data only — reproducible
        pseudo-vectors so offline tests can exercise search."""
        e1 = DeterministicTestEmbedder(dimension=16)
        e2 = DeterministicTestEmbedder(dimension=16)
        v1 = e1.embed(["alpha", "beta"])
        v2 = e2.embed(["alpha", "beta"])
        assert v1 == v2
        assert len(v1) == 2
        assert len(v1[0]) == 16
        # different text -> different vector (as hash-based data)
        assert e1.embed(["alpha"])[0] != e1.embed(["gamma"])[0]

    def test_test_embedder_rejects_tiny_dimension(self):
        with pytest.raises(DataValidationError):
            DeterministicTestEmbedder(dimension=2)

    def test_embed_into_store_roundtrip(self, tmp_path):
        eng = make_engine(tmp_path)
        store = SqliteVectorStore(eng, dimension=32)
        provider = DeterministicTestEmbedder(dimension=32)
        out = embed_into_store(
            provider,
            store,
            "finance",
            [
                ("doc1", "market risk report", {"kind": "doc"}),
                ("doc2", "quarterly earnings", {"kind": "doc"}),
            ],
        )
        assert len(out) == 2
        assert store.count() == 2
        # searching with an embedded query returns results
        q = provider.embed(["market risk report"])[0]
        matches = store.search(q, namespace="finance", k=1)
        assert matches[0].record.id == "doc1"
        eng.close()

    def test_embed_count_mismatch_detected(self, store):
        class LyingProvider(DeterministicTestEmbedder):
            def embed(self, texts):  # type: ignore[override]
                return super().embed(texts[:1])

        with pytest.raises(VectorError):
            embed_into_store(
                LyingProvider(dimension=32),
                store,
                "finance",
                [("a", "one", {}), ("b", "two", {})],
            )
