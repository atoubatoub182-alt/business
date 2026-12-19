"""Knowledge graph: edges, traversal, cycles, bounds, integrity."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import (
    GraphMemoryError,
    GraphTraversalMemoryError,
    RetrievalLimitError,
)


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestLink:
    def test_link_creates_edge(self, env):
        _, mod, ids = env
        edge, created = mod.graph.link(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            evidence_refs=["ev-1"])
        assert created is True
        assert edge["rel_type"] == "LISTED_ON"
        assert edge["edge_id"].startswith("gedge-")

    def test_link_idempotent(self, env):
        _, mod, ids = env
        a, c1 = mod.graph.link(ids["apple"], ids["nasdaq"], "LISTED_ON")
        b, c2 = mod.graph.link(ids["apple"], ids["nasdaq"], "LISTED_ON")
        assert c1 is True and c2 is False
        assert a["edge_id"] == b["edge_id"]

    def test_self_edge_rejected(self, env):
        _, mod, ids = env
        with pytest.raises(GraphMemoryError, match="self"):
            mod.graph.link(ids["apple"], ids["apple"], "OWNS")

    def test_missing_endpoints_rejected(self, env):
        _, mod, ids = env
        with pytest.raises(GraphMemoryError, match="endpoints"):
            mod.graph.link("", ids["nasdaq"], "OWNS")

    def test_bad_rel_type_rejected(self, env):
        _, mod, ids = env
        with pytest.raises(GraphMemoryError, match="rel_type"):
            mod.graph.link(ids["apple"], ids["nasdaq"], "x" * 80)

    def test_edge_direction_query(self, env):
        _, mod, ids = env
        mod.graph.link(ids["apple"], ids["nasdaq"], "LISTED_ON")
        out = mod.graph.edges(from_id=ids["apple"])
        inn = mod.graph.edges(to_id=ids["nasdaq"])
        assert len(out) == 1 and len(inn) == 1


class TestNodeKind:
    def test_known_prefixes(self, env):
        from omar_memory import KnowledgeGraph
        assert KnowledgeGraph.node_kind("ent-abc") == "entity"
        assert KnowledgeGraph.node_kind("fact-abc") == "fact"
        assert KnowledgeGraph.node_kind("evt-abc") == "event"
        assert KnowledgeGraph.node_kind("ana-abc") == "analysis"
        assert KnowledgeGraph.node_kind("ev-abc") == "evidence"
        assert KnowledgeGraph.node_kind(
            "equity:NASDAQ:AAPL") == "instrument"
        assert KnowledgeGraph.node_kind("weird") == "unknown"


class TestTraverse:
    def test_bfs_basic(self, env):
        _, mod, ids = env
        mod.graph.link(ids["apple"], ids["nasdaq"], "LISTED_ON")
        mod.graph.link(ids["apple"], ids["wire"], "SUPPLIES")
        t = mod.graph.traverse(ids["apple"], max_depth=3)
        assert t["node_count"] == 3
        assert len(t["edges"]) == 2
        assert t["cycles_detected"] is False
        assert t["truncated"] is False

    def test_depth_limit(self, env):
        _, mod, ids = env
        # chain: apple -> nasdaq -> wire -> (link back for cycle)
        mod.graph.link(ids["apple"], ids["nasdaq"], "RELATED_TO")
        mod.graph.link(ids["nasdaq"], ids["wire"], "RELATED_TO")
        mod.graph.link(ids["wire"], ids["apple"], "RELATED_TO")
        t = mod.graph.traverse(ids["apple"], max_depth=1)
        assert all(n["depth"] <= 1 for n in t["nodes"])
        assert t["node_count"] == 2  # start + 1 hop

    def test_cycle_detection(self, env):
        _, mod, ids = env
        mod.graph.link(ids["apple"], ids["nasdaq"], "RELATED_TO")
        mod.graph.link(ids["nasdaq"], ids["wire"], "RELATED_TO")
        mod.graph.link(ids["wire"], ids["apple"], "RELATED_TO")
        t = mod.graph.traverse(ids["apple"], max_depth=6)
        assert t["cycles_detected"] is True
        assert t["cycle_count"] >= 1
        # no infinite loop, each node once
        ids_seen = [n["id"] for n in t["nodes"]]
        assert len(ids_seen) == len(set(ids_seen))

    def test_node_limit_truncates(self, env):
        _, mod, ids = env
        # build a star with many leaves
        leaves = []
        for i in range(30):
            e, _ = mod.create_entity("company", f"Leaf {i}")
            leaves.append(e.entity_id)
            mod.graph.link(ids["apple"], e.entity_id, "RELATED_TO")
        t = mod.graph.traverse(ids["apple"], max_depth=2, limit=10)
        assert t["node_count"] <= 11
        assert t["truncated"] is True

    def test_rel_type_filter(self, env):
        _, mod, ids = env
        mod.graph.link(ids["apple"], ids["nasdaq"], "LISTED_ON")
        mod.graph.link(ids["apple"], ids["wire"], "SUPPLIES")
        t = mod.graph.traverse(ids["apple"], rel_type="LISTED_ON")
        assert len(t["edges"]) == 1
        assert t["edges"][0]["rel_type"] == "LISTED_ON"

    def test_direction_in(self, env):
        _, mod, ids = env
        mod.graph.link(ids["wire"], ids["apple"], "SUPPLIES")
        t = mod.graph.traverse(ids["apple"], direction="in")
        assert any(n["id"] == ids["wire"] for n in t["nodes"])

    def test_direction_both(self, env):
        _, mod, ids = env
        mod.graph.link(ids["wire"], ids["apple"], "SUPPLIES")
        mod.graph.link(ids["apple"], ids["nasdaq"], "LISTED_ON")
        t = mod.graph.traverse(ids["apple"], direction="both")
        assert t["node_count"] == 3

    def test_invalid_direction(self, env):
        _, mod, ids = env
        with pytest.raises(GraphTraversalMemoryError,
                           match="direction"):
            mod.graph.traverse(ids["apple"], direction="sideways")

    def test_depth_capped_by_policy(self, env):
        _, mod, ids = env
        t = mod.graph.traverse(ids["apple"], max_depth=99)
        # module default max_depth=6
        assert t["depth_reached"] <= 6

    def test_missing_nodes_reported(self, env):
        _, mod, ids = env
        # link to an opaque evidence id — present by namespace; link
        # to dangling memory id via raw edge injection
        from omar_data.types import FilterSpec  # noqa: F401
        mod.graph._store._upsert("memory_edges", "edge_id", {
            "edge_id": "gedge-" + "f" * 32,
            "from_id": ids["apple"], "to_id": "ent-" + "d" * 32,
            "rel_type": "RELATED_TO", "valid_from": None,
            "valid_to": None, "status": "active",
            "evidence_refs_json": "[]", "properties_json": "{}",
            "content_digest": "x", "created_at": ts(0),
            "namespace": "memory",
        })
        t = mod.graph.traverse(ids["apple"], max_depth=3)
        assert "ent-" + "d" * 32 in t["missing_nodes"]

    def test_deterministic_ordering(self, env):
        _, mod, ids = env
        for name in ("Zeta", "Alpha", "Mid"):
            e, _ = mod.create_entity("company", name)
            mod.graph.link(ids["apple"], e.entity_id, "RELATED_TO")
        t1 = mod.graph.traverse(ids["apple"])
        t2 = mod.graph.traverse(ids["apple"])
        assert [n["id"] for n in t1["nodes"]] == \
            [n["id"] for n in t2["nodes"]]


class TestIntegrity:
    def test_clean_graph_ok(self, env):
        _, mod, ids = env
        mod.graph.link(ids["apple"], ids["nasdaq"], "LISTED_ON")
        out = mod.graph.integrity_check()
        assert out["ok"] is True
        assert out["edges_checked"] == 1

    def test_dangling_detected(self, env):
        _, mod, ids = env
        mod.graph._store._upsert("memory_edges", "edge_id", {
            "edge_id": "gedge-" + "e" * 32,
            "from_id": ids["apple"], "to_id": "ent-" + "d" * 32,
            "rel_type": "RELATED_TO", "valid_from": None,
            "valid_to": None, "status": "active",
            "evidence_refs_json": "[]", "properties_json": "{}",
            "content_digest": "x", "created_at": ts(0),
            "namespace": "memory",
        })
        out = mod.graph.integrity_check()
        assert out["ok"] is False
        assert "ent-" + "d" * 32 in out["missing_nodes"]

    def test_self_loop_detected(self, env):
        _, mod, ids = env
        mod.graph._store._upsert("memory_edges", "edge_id", {
            "edge_id": "gedge-" + "a" * 32,
            "from_id": ids["apple"], "to_id": ids["apple"],
            "rel_type": "RELATED_TO", "valid_from": None,
            "valid_to": None, "status": "active",
            "evidence_refs_json": "[]", "properties_json": "{}",
            "content_digest": "x", "created_at": ts(0),
            "namespace": "memory",
        })
        out = mod.graph.integrity_check()
        assert out["self_loops"] == 1
        assert out["ok"] is False

    def test_module_integrity_check(self, env):
        _, mod, ids = env
        mod.graph.link(ids["apple"], ids["nasdaq"], "LISTED_ON")
        out = mod.run_integrity_check()
        assert out["ok"] is True
        assert "memory_facts" in out["counts"]


class TestChains:
    def test_chain_for_claim(self, env):
        _, mod, ids = env
        mod.graph.link("ev-abc", "clm-xyz", "SUPPORTED_BY")
        mod.graph.link(ids["apple"], "clm-xyz", "RELATED_TO")
        chain = mod.graph.chain_for_claim("clm-xyz")
        assert chain["claim_id"] == "clm-xyz"
        assert "ev-abc" in chain["evidence_chain"]
        assert len(chain["edges"]) == 2

    def test_stats(self, env):
        _, mod, ids = env
        mod.graph.link(ids["apple"], ids["nasdaq"], "LISTED_ON")
        stats = mod.graph.stats()
        assert stats["edges"] == 1
        assert stats["max_depth"] == 6
