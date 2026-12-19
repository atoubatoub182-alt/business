"""Evidence relationship graph on top of ``omar_data`` storage.

No external graph database: edges live in one repository table.
Traversal is bounded (depth + node caps from policy), deterministic
(ordered results), cycle-safe (visited set), and honest about missing
nodes (reported, never silently dropped).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Mapping

from omar_data.versioning import content_hash

from .errors import GraphError, GraphTraversalError
from .models import EvidenceEdge, iso, now_utc
from .policy import EvidencePolicyRegistry
from .store import EvidenceStore
from .types import RelationshipType

__all__ = ["EvidenceGraph"]

_Emit = Callable[[str, Mapping[str, Any]], None] | None

#: Node kinds resolvable from stores; ``external:`` nodes (instruments,
#: periods) are allowed as endpoints but never resolved.
_NODE_KINDS = ("evidence", "claim", "source", "conflict")


class EvidenceGraph:
    """Persistent, bounded evidence relationship graph."""

    def __init__(
        self,
        store: EvidenceStore,
        *,
        policies: EvidencePolicyRegistry | None = None,
        emit: _Emit = None,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._store = store
        self._policies = policies or EvidencePolicyRegistry()
        self._emit = emit
        self._clock = clock

    # -- node resolution ---------------------------------------------------
    def node_kind(self, node_id: str) -> str:
        if not node_id or not isinstance(node_id, str):
            return "missing"
        if self._store.get_evidence(node_id) is not None:
            return "evidence"
        if self._store.get_claim(node_id) is not None:
            return "claim"
        if self._store.get_source(node_id) is not None:
            return "source"
        if self._store.get_conflict(node_id) is not None:
            return "conflict"
        if ":" in node_id or node_id.startswith(("period:", "instrument:")):
            return "external"
        return "missing"

    # -- linking -----------------------------------------------------------
    def link(
        self,
        from_id: str,
        to_id: str,
        rel_type: RelationshipType | str,
        **metadata: Any,
    ) -> tuple[EvidenceEdge, bool]:
        """Create (or fetch) an edge.  Returns ``(edge, created)``.

        Nodes must exist (evidence/claim/source/conflict) or be
        explicitly external (``instrument:…`` / ``period:…``).
        """
        rel = (rel_type if isinstance(rel_type, RelationshipType)
               else RelationshipType(str(rel_type)))
        for nid in (from_id, to_id):
            kind = self.node_kind(nid)
            if kind == "missing":
                raise GraphError(
                    f"unknown graph node {nid!r}",
                    context={"node": nid, "rel": rel.value})
        edge_id = "edg-" + content_hash({
            "f": from_id, "t": to_id, "r": rel.value})[:32]
        existing = self._store.get_edge(edge_id)
        if existing is not None:
            return existing, False
        edge = EvidenceEdge(
            edge_id=edge_id,
            from_id=from_id,
            to_id=to_id,
            rel_type=rel,
            metadata=dict(metadata),
            created_at=self._clock(),
        )
        created = self._store.add_edge(edge)
        if created and self._emit:
            self._emit("evidence.graph_updated", {
                "edge_id": edge.edge_id,
                "from_id": from_id,
                "to_id": to_id,
                "rel_type": rel.value,
            })
        return edge, created

    def edges(self, node_id: str, *, rel_type: RelationshipType | str | None = None,
              direction: str = "both", limit: int = 500
              ) -> list[EvidenceEdge]:
        rel = None
        if rel_type is not None:
            rel = (rel_type if isinstance(rel_type, RelationshipType)
                   else RelationshipType(str(rel_type))).value
        outbound = direction in ("both", "out")
        inbound = direction in ("both", "in")
        return self._store.edges_for(
            node_id, rel_type=rel, outbound=outbound, inbound=inbound,
            limit=limit)

    # -- traversal ---------------------------------------------------------
    def traverse(
        self,
        start: str,
        *,
        rel_type: RelationshipType | str | None = None,
        max_depth: int = 3,
        direction: str = "out",
        limit: int = 500,
    ) -> dict[str, Any]:
        """Bounded BFS with cycle detection and missing-node report."""
        policy = self._policies.evidence()
        depth_cap = min(max(1, int(max_depth)), policy.max_graph_depth)
        node_cap = min(max(1, int(limit)), policy.max_graph_nodes)
        if direction not in ("out", "in", "both"):
            raise GraphTraversalError(
                f"invalid direction {direction!r}",
                context={"direction": direction})
        rel = None
        if rel_type is not None:
            rel = (rel_type if isinstance(rel_type, RelationshipType)
                   else RelationshipType(str(rel_type))).value

        if self.node_kind(start) == "missing":
            raise GraphTraversalError(
                f"start node {start!r} not found",
                context={"start": start})

        visited: dict[str, int] = {start: 0}
        frontier: list[str] = [start]
        edges_out: dict[str, EvidenceEdge] = {}
        missing: set[str] = set()
        cycles = 0
        truncated = False

        for depth in range(1, depth_cap + 1):
            if not frontier:
                break
            nxt: list[str] = []
            for node in sorted(frontier):
                for edge in self._store.edges_for(
                        node, rel_type=rel,
                        outbound=direction in ("out", "both"),
                        inbound=direction in ("in", "both"),
                        limit=node_cap):
                    other = (edge.to_id if edge.from_id == node
                             else edge.from_id)
                    if other == node:
                        continue
                    if edge.edge_id in edges_out:
                        continue
                    edges_out[edge.edge_id] = edge
                    kind = self.node_kind(other)
                    if kind == "missing":
                        missing.add(other)
                        continue
                    if other in visited:
                        if depth <= depth_cap:
                            cycles += 1
                        continue
                    if len(visited) >= node_cap:
                        truncated = True
                        continue
                    visited[other] = depth
                    nxt.append(other)
            frontier = nxt
            if truncated:
                break

        nodes = [
            {"id": nid, "depth": d, "kind": self.node_kind(nid)}
            for nid, d in sorted(visited.items(),
                                 key=lambda kv: (kv[1], kv[0]))
        ]
        return {
            "start": start,
            "nodes": nodes,
            "edges": [e.as_dict() for e in
                      sorted(edges_out.values(),
                             key=lambda e: (e.from_id, e.to_id,
                                            e.rel_type.value))],
            "missing_nodes": sorted(missing),
            "cycles_detected": cycles > 0,
            "cycle_count": cycles,
            "truncated": truncated,
            "depth_reached": max((d for d in visited.values()), default=0),
            "node_count": len(nodes),
        }

    # -- claim chain -------------------------------------------------------
    def chain_for_claim(
        self, claim_id: str, *, max_depth: int = 4
    ) -> dict[str, Any]:
        """Evidence chain behind a claim (SUPPORTS/CONTRADICTS + hops)."""
        if self.node_kind(claim_id) != "claim":
            raise GraphError(
                f"unknown claim {claim_id!r}",
                context={"claim_id": claim_id})
        result = self.traverse(
            claim_id, max_depth=max_depth, direction="in",
            limit=self._policies.evidence().max_graph_nodes)
        # follow DERIVED_FROM / REFERENCES outwards from evidence too
        extra = self.traverse(
            claim_id, rel_type=RelationshipType.DERIVED_FROM,
            max_depth=max_depth, direction="in",
            limit=self._policies.evidence().max_graph_nodes)
        seen_edges = {e["edge_id"] for e in result["edges"]}
        for e in extra["edges"]:
            if e["edge_id"] not in seen_edges:
                result["edges"].append(e)
                seen_edges.add(e["edge_id"])
        result["missing_nodes"] = sorted(
            set(result["missing_nodes"]) | set(extra["missing_nodes"]))
        chain = sorted(
            n["id"] for n in result["nodes"] if n["kind"] == "evidence")
        result["evidence_chain"] = chain
        return result

    # -- integrity ---------------------------------------------------------
    def integrity_check(self) -> dict[str, Any]:
        """Validate stored edges: duplicates, self-loops, missing nodes."""
        edges = self._store.all_edges(limit=500)
        triples: dict[tuple[str, str, str], int] = {}
        missing: set[str] = set()
        self_loops = 0
        for e in edges:
            key = (e.from_id, e.to_id, e.rel_type.value)
            triples[key] = triples.get(key, 0) + 1
            if e.from_id == e.to_id:
                self_loops += 1
            for nid in (e.from_id, e.to_id):
                if self.node_kind(nid) == "missing":
                    missing.add(nid)
        duplicates = {f"{k[0]}|{k[1]}|{k[2]}": v
                      for k, v in triples.items() if v > 1}
        total = self._store.count_edges()
        return {
            "edges_checked": len(edges),
            "edges_total": total,
            "duplicate_triples": duplicates,
            "self_loops": self_loops,
            "missing_nodes": sorted(missing),
            "ok": not duplicates and self_loops == 0 and not missing,
        }

    def count(self) -> int:
        return self._store.count_edges()
