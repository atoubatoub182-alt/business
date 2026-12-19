"""Evidence graph: linking, traversal, cycles, limits, integrity."""

from __future__ import annotations

import pytest

from evidence_utils import close, make_evidence_engine, market_evidence

from omar_evidence import GraphError, GraphTraversalError, RelationshipType


def _seed_claim_with_evidence(mod):
    rec, _ = market_evidence(mod, close="100.00")
    claim, _ = mod.claims.create(
        text="close 100", category="market_data",
        subject="equity:NASDAQ:AAPL", predicate="close",
        value="100.00")
    mod.graph.link(rec.evidence_id, claim.claim_id,
                   RelationshipType.SUPPORTS)
    return rec, claim


def test_link_and_idempotency(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, claim = _seed_claim_with_evidence(mod)
        edge, created = mod.graph.link(
            rec.evidence_id, claim.claim_id, RelationshipType.SUPPORTS)
        assert created is False  # triple already exists
        # distinct relation is a new edge
        edge2, created2 = mod.graph.link(
            rec.evidence_id, claim.claim_id, RelationshipType.REFERENCES)
        assert created2 is True
        assert edge2.edge_id != edge.edge_id
        assert mod.graph.count() == 2
    finally:
        close(engine)


def test_unknown_node_rejected(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        with pytest.raises(GraphError):
            mod.graph.link("ghost", "phantom", RelationshipType.SUPPORTS)
        # external node kinds are allowed
        rec, _ = market_evidence(mod, close="1.00")
        edge, _ = mod.graph.link(
            rec.evidence_id, "instrument:equity:NASDAQ:AAPL",
            RelationshipType.RELATED_TO)
        assert edge.to_id.startswith("instrument:")
    finally:
        close(engine)


def test_traverse_bounded_and_deterministic(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, claim = _seed_claim_with_evidence(mod)
        # build a small chain: claim → evidence → source node
        mod.graph.link(rec.evidence_id, "source:wire_a",
                       RelationshipType.RELATED_TO)
        out1 = mod.graph.traverse(claim.claim_id, direction="in",
                                  max_depth=3)
        out2 = mod.graph.traverse(claim.claim_id, direction="in",
                                  max_depth=3)
        assert out1["nodes"] == out2["nodes"]  # deterministic ordering
        kinds = {n["kind"] for n in out1["nodes"]}
        assert "evidence" in kinds
        assert out1["cycles_detected"] is False
        assert out1["depth_reached"] <= 3
        # depth cap enforced
        shallow = mod.graph.traverse(claim.claim_id, direction="in",
                                     max_depth=1)
        assert shallow["depth_reached"] <= 1
    finally:
        close(engine)


def test_cycle_detection(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path, seed_sources=False)
    try:
        mod.sources.register("s1")
        mod.sources.register("s2")
        mod.sources.register("s3")
        mod.graph.link("s1", "s2", RelationshipType.RELATED_TO)
        mod.graph.link("s2", "s3", RelationshipType.RELATED_TO)
        mod.graph.link("s3", "s1", RelationshipType.RELATED_TO)  # cycle
        result = mod.graph.traverse("s1", direction="out", max_depth=6)
        assert result["cycles_detected"] is True
        # no duplicates / infinite loop: each node visited once
        ids = [n["id"] for n in result["nodes"]]
        assert len(ids) == len(set(ids))
        assert set(ids) == {"s1", "s2", "s3"}
    finally:
        close(engine)


def test_missing_nodes_reported(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = market_evidence(mod, close="1.00")
        # external node is fine; a store-less id shows as missing when
        # an edge row references it (simulate by linking external then
        # checking integrity against a removed target)
        mod.graph.link(rec.evidence_id, "period:2026-12-17",
                       RelationshipType.RELATED_TO)
        # node_kind of unknown plain id → missing
        assert mod.graph.node_kind("no-such-node") == "missing"
        # traversal start must exist
        with pytest.raises(GraphTraversalError):
            mod.graph.traverse("no-such-node")
        # edges to missing plain ids are surfaced by integrity_check
        from omar_evidence.store import SCHEMAS
        mod.graph._store._repo(SCHEMAS[6]).insert({
            "edge_id": "edg-manual",
            "from_id": rec.evidence_id,
            "to_id": "vanished-node",
            "rel_type": "related_to",
            "metadata": "{}",
            "created_at": "2026-12-18T10:00:00+00:00",
        })
        check = mod.graph.integrity_check()
        assert check["ok"] is False
        assert "vanished-node" in check["missing_nodes"]
    finally:
        close(engine)


def test_duplicate_edges_rejected(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, claim = _seed_claim_with_evidence(mod)
        # force-insert a duplicate triple with a different edge id
        from omar_evidence.store import SCHEMAS
        repo = mod.graph._store._repo(SCHEMAS[6])
        try:
            repo.insert({
                "edge_id": "edg-dup",
                "from_id": rec.evidence_id,
                "to_id": claim.claim_id,
                "rel_type": "supports",
                "metadata": "{}",
                "created_at": "2026-12-18T10:00:00+00:00",
            })
            # unique index should reject it
            dup_rejected = False
        except Exception:
            dup_rejected = True
        assert dup_rejected, "unique triple index must reject duplicates"
        check = mod.graph.integrity_check()
        assert check["duplicate_triples"] == {}
        assert check["ok"] is True
    finally:
        close(engine)


def test_depth_limit_from_policy(tmp_path):
    engine, mod, _ = make_evidence_engine(
        tmp_path, module_cfg={"policy": {"evidence": {
            "max_graph_depth": 2}}})
    try:
        mod.sources.register("p1")
        mod.sources.register("p2")
        mod.sources.register("p3")
        mod.sources.register("p4")
        mod.graph.link("p1", "p2", RelationshipType.RELATED_TO)
        mod.graph.link("p2", "p3", RelationshipType.RELATED_TO)
        mod.graph.link("p3", "p4", RelationshipType.RELATED_TO)
        result = mod.graph.traverse("p1", direction="out", max_depth=99)
        # policy caps at 2 → p4 unreachable
        ids = {n["id"] for n in result["nodes"]}
        assert "p4" not in ids
        assert "p3" in ids
    finally:
        close(engine)


def test_chain_for_claim(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, claim = _seed_claim_with_evidence(mod)
        chain = mod.graph.chain_for_claim(claim.claim_id)
        assert rec.evidence_id in chain["evidence_chain"]
        assert chain["edges"]
        with pytest.raises(GraphError):
            mod.graph.chain_for_claim("not-a-claim")
    finally:
        close(engine)


def test_invalid_direction_rejected(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        _, claim = _seed_claim_with_evidence(mod)
        with pytest.raises(GraphTraversalError):
            mod.graph.traverse(claim.claim_id, direction="sideways")
    finally:
        close(engine)
