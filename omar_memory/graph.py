"""Knowledge graph — persistent edges with bounded, deterministic,
cycle-safe traversal.

Design decision (documented): the evidence graph in ``omar_evidence``
covers the *evidence domain* (evidence ↔ claims ↔ sources) and is
reused unchanged for those nodes. Knowledge-domain edges (entities,
facts, events, analyses) live in ``memory_edges`` with the **same
traversal semantics**: stable content-derived edge ids, idempotent
insert via a unique ``(from, to, rel_type)`` index, BFS with visited
set (cycle-safe), depth/node caps from policy, deterministic ordering
and an integrity check that reports dangling references.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from .errors import (
    GraphMemoryError,
    GraphTraversalMemoryError,
    RetrievalLimitError,
)
from .models import (
    KnowledgeEvidenceRef,
    content_hash,
    utcnow_iso,
)
from .store import MemoryStore, MAX_PAGE
from .types import KnowledgeStatus

#: default bounds (policy-overridable at module wiring)
DEFAULT_MAX_DEPTH = 6
DEFAULT_MAX_NODES = 500


class KnowledgeGraph:
    """Bounded persistent knowledge graph."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        max_depth: int = DEFAULT_MAX_DEPTH,
        max_nodes: int = DEFAULT_MAX_NODES,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda t, p: None)
        self._max_depth = max(1, min(int(max_depth), 12))
        self._max_nodes = max(1, min(int(max_nodes), 5000))

    @property
    def max_depth(self) -> int:
        """Configured traversal depth cap (hard-bound ≤ 12)."""
        return self._max_depth

    @property
    def max_nodes(self) -> int:
        """Configured traversal node cap (hard-bound ≤ 5000)."""
        return self._max_nodes

    # ------------------------------------------------------------------
    @staticmethod
    def node_kind(node_id: str) -> str:
        for prefix, kind in (
            ("ent-", "entity"), ("fact-", "fact"), ("evt-", "event"),
            ("ana-", "analysis"), ("obs-", "observation"),
            ("col-", "collection"), ("task-", "task"),
            ("ev-", "evidence"), ("clm-", "claim"),
            ("mrg-", "merge"),
        ):
            if node_id.startswith(prefix):
                return kind
        if ":" in node_id:
            head = node_id.split(":", 1)[0]
            if head in ("equity", "etf", "index", "fund", "bond",
                        "commodity", "cryptocurrency", "currency",
                        "fx", "macro", "source", "instrument"):
                return "instrument" if head in (
                    "equity", "etf", "index", "fund", "bond",
                    "commodity", "cryptocurrency", "currency", "fx") \
                    else "external"
            return "external"
        return "unknown"

    def link(
        self,
        from_id: str,
        to_id: str,
        rel_type: str,
        *,
        valid_from: str | None = None,
        valid_to: str | None = None,
        evidence_refs: Sequence[Any] = (),
        properties: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Idempotent edge insertion → ``(edge, created)``."""
        if not from_id or not to_id:
            raise GraphMemoryError("edge endpoints required")
        if from_id == to_id:
            raise GraphMemoryError("self-edges are not allowed")
        rt = str(rel_type).strip().upper()
        if not rt or len(rt) > 64:
            raise GraphMemoryError(f"invalid rel_type: {rel_type!r}")
        digest = content_hash({"f": from_id, "t": to_id, "r": rt})
        edge_id = f"gedge-{digest[:32]}"
        from .models import iso
        ev = tuple(_ev(e) for e in evidence_refs)
        row, created = self._store._upsert("memory_edges", "edge_id", {
            "edge_id": edge_id, "from_id": from_id, "to_id": to_id,
            "rel_type": rt, "valid_from": iso(valid_from,
                                              field_name="valid_from"),
            "valid_to": iso(valid_to, field_name="valid_to"),
            "status": KnowledgeStatus.ACTIVE.value,
            "evidence_refs_json": self._store._j(
                [e.as_dict() for e in ev]),
            "properties_json": self._store._j(dict(properties or {})),
            "content_digest": digest,
            "created_at": utcnow_iso(),
            "namespace": self._store.namespace,
        })
        edge = {
            "edge_id": row["edge_id"], "from_id": row["from_id"],
            "to_id": row["to_id"], "rel_type": row["rel_type"],
            "valid_from": row.get("valid_from"),
            "valid_to": row.get("valid_to"), "status": row["status"],
            "created_at": row["created_at"],
        }
        if created:
            self._emit("memory.relationship_created", {
                "schema": "memory.v1", "edge_id": edge_id,
                "from_id": from_id, "to_id": to_id, "rel_type": rt,
                "via": "graph",
            })
        return edge, created

    def edges(
        self, *, from_id: str | None = None, to_id: str | None = None,
        rel_type: str | None = None, limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        rows = self._store.list_relationships(
            from_id=from_id, to_id=to_id, rel_type=rel_type,
            status=None, limit=min(int(limit), MAX_PAGE),
            offset=int(offset))
        # graph edges live in memory_edges — query that table directly
        from omar_data.types import FilterSpec
        filters = []
        if from_id:
            filters.append(FilterSpec("from_id", "eq", from_id))
        if to_id:
            filters.append(FilterSpec("to_id", "eq", to_id))
        if rel_type:
            filters.append(FilterSpec("rel_type", "eq",
                                      str(rel_type).upper()))
        raw = self._store._repo("memory_edges").list(
            filters=filters, limit=min(int(limit), MAX_PAGE),
            offset=int(offset))
        return [
            {"edge_id": r["edge_id"], "from_id": r["from_id"],
             "to_id": r["to_id"], "rel_type": r["rel_type"],
             "valid_from": r.get("valid_from"),
             "valid_to": r.get("valid_to"), "status": r["status"],
             "created_at": r["created_at"]}
            for r in raw
        ]

    # ------------------------------------------------------------------
    def traverse(
        self,
        start: str,
        *,
        rel_type: str | None = None,
        max_depth: int = 3,
        direction: str = "out",
        limit: int = 500,
    ) -> dict[str, Any]:
        """Deterministic bounded BFS.

        Returns ``{start, nodes[{id, depth, kind}], edges[],
        missing_nodes[], cycles_detected, cycle_count, truncated,
        depth_reached, node_count}``.
        """
        if direction not in ("out", "in", "both"):
            raise GraphTraversalMemoryError(
                f"invalid direction: {direction!r}")
        depth_cap = max(0, min(int(max_depth), self._max_depth))
        node_cap = max(1, min(int(limit), self._max_nodes))

        from omar_data.types import FilterSpec
        repo = self._store._repo("memory_edges")

        def fetch(node: str) -> list[dict[str, Any]]:
            filters = []
            if direction in ("out", "both"):
                filters.append(FilterSpec("from_id", "eq", node))
            rows = list(repo.list(filters=filters, limit=node_cap * 2))
            if direction in ("in", "both"):
                filters_in = [FilterSpec("to_id", "eq", node)]
                rows += list(repo.list(filters=filters_in,
                                       limit=node_cap * 2))
            if rel_type:
                want = str(rel_type).upper()
                rows = [r for r in rows if r["rel_type"] == want]
            # deterministic order
            rows.sort(key=lambda r: (r["rel_type"], r["edge_id"]))
            return rows

        visited: dict[str, int] = {start: 0}
        order: list[dict[str, Any]] = [{"id": start, "depth": 0,
                                        "kind": self.node_kind(start)}]
        seen_edges: dict[str, dict[str, Any]] = {}
        queue: list[str] = [start]
        cycles = 0
        truncated = False
        depth_reached = 0
        missing: list[str] = []

        while queue and len(visited) < node_cap:
            node = queue.pop(0)
            depth = visited[node]
            if depth >= depth_cap:
                continue
            depth_reached = max(depth_reached, depth + 1)
            for row in fetch(node):
                if row["edge_id"] in seen_edges:
                    continue
                if len(visited) >= node_cap:
                    truncated = True
                    break
                seen_edges[row["edge_id"]] = {
                    "edge_id": row["edge_id"],
                    "from_id": row["from_id"],
                    "to_id": row["to_id"], "rel_type": row["rel_type"],
                }
                other = (row["to_id"] if row["from_id"] == node
                         else row["from_id"])
                if other in visited:
                    cycles += 1          # back-edge to visited node
                    continue
                if not self._node_present(other):
                    missing.append(other)
                visited[other] = depth + 1
                order.append({"id": other, "depth": depth + 1,
                              "kind": self.node_kind(other)})
                queue.append(other)
            if len(visited) >= node_cap:
                truncated = truncated or bool(queue)

        return {
            "start": start,
            "nodes": order,
            "edges": sorted(seen_edges.values(),
                            key=lambda e: e["edge_id"]),
            "missing_nodes": sorted(set(missing)),
            "cycles_detected": cycles > 0,
            "cycle_count": cycles,
            "truncated": truncated,
            "depth_reached": depth_reached,
            "node_count": len(order),
        }

    def _node_present(self, node_id: str) -> bool:
        """Endpoint exists in memory OR is a known external namespace."""
        if self._store.get_entity(node_id) is not None:
            return True
        if self._store.get_fact(node_id) is not None:
            return True
        if self._store.get_event(node_id) is not None:
            return True
        if self._store.get_analysis(node_id) is not None:
            return True
        if self._store.get_observation(node_id) is not None:
            return True
        if node_id.startswith(("ent-", "fact-", "evt-", "ana-",
                               "obs-", "col-", "task-", "mrg-")):
            return False
        return node_id.startswith(("ev-", "clm-", "src-")) or \
            ":" in node_id

    # ------------------------------------------------------------------
    def chain_for_claim(self, claim_id: str) -> dict[str, Any]:
        """Evidence chain view for a claim id (edges into/out of it)."""
        out_edges = self.edges(to_id=claim_id, limit=200)
        in_edges = self.edges(from_id=claim_id, limit=200)
        evidence_chain = sorted(
            {e["from_id"] for e in out_edges
             if e["rel_type"] in ("SUPPORTED_BY", "DERIVED_FROM",
                                  "REFERENCES")}
            | {e["to_id"] for e in in_edges
               if e["rel_type"] in ("SUPPORTS", "REFERENCES")})
        return {
            "claim_id": claim_id,
            "evidence_chain": evidence_chain,
            "edges": sorted({e["edge_id"]: e for e in
                             out_edges + in_edges}.values(),
                            key=lambda e: e["edge_id"]),
        }

    def integrity_check(self) -> dict[str, Any]:
        """Detect duplicate triples, self-loops and dangling nodes."""
        repo = self._store._repo("memory_edges")
        rows = repo.list(limit=MAX_PAGE)
        seen: set[tuple[str, str, str]] = set()
        duplicates = 0
        self_loops = 0
        dangling: list[str] = []
        for r in rows:
            triple = (r["from_id"], r["to_id"], r["rel_type"])
            if triple in seen:
                duplicates += 1
            seen.add(triple)
            if r["from_id"] == r["to_id"]:
                self_loops += 1
            for endpoint in (r["from_id"], r["to_id"]):
                if not self._node_present(endpoint):
                    dangling.append(endpoint)
        return {
            "edges_checked": len(rows),
            "duplicate_triples": duplicates,
            "self_loops": self_loops,
            "missing_nodes": sorted(set(dangling)),
            "ok": duplicates == 0 and self_loops == 0
                  and not dangling,
        }

    def count(self) -> int:
        return self._store.counts().get("memory_edges", 0)

    def stats(self) -> dict[str, Any]:
        return {
            "edges": self.count(),
            "max_depth": self._max_depth,
            "max_nodes": self._max_nodes,
            "checked_at": utcnow_iso(),
        }


def _ev(e: Any) -> KnowledgeEvidenceRef:
    if isinstance(e, KnowledgeEvidenceRef):
        return e
    if isinstance(e, Mapping):
        return KnowledgeEvidenceRef(**dict(e))
    return KnowledgeEvidenceRef(evidence_id=str(e))
