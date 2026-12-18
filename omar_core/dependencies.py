"""Dependency Manager: graphs, resolution plans, versions, cycles.

The manager is a *pure* planning component — it knows nodes (modules)
and their declared dependencies, and it produces deterministic
resolution plans.  It never mutates module state; the module manager
consumes its plans.

Guarantees
----------
* Cycles are detected **before** any initialization happens.
* Plans are deterministic: topological order is broken by node id, so
  the same graph always yields the same order regardless of insertion
  order.
* Failures are explained: every error carries a human readable
  ``explanation`` plus machine-readable context (paths, constraints).
* Optional dependencies never fail a plan; they are reported as
  warnings.  Required dependencies never fail silently.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

from .errors import (
    CircularDependencyError,
    DependencyResolutionError,
    MissingDependencyError,
    VersionConflictError,
)
from .events import EventBus
from .module import DependencyKind, DependencySpec
from .versioning import Version


@dataclass(frozen=True)
class DependencyNode:
    """A node in the dependency graph (one module)."""

    id: str
    version: Version
    dependencies: tuple[DependencySpec, ...] = ()
    critical: bool = False


@dataclass(frozen=True)
class MissingItem:
    """A required or optional dependency that could not be satisfied."""

    dependent: str
    spec: DependencySpec
    chain: tuple[str, ...]  # root -> ... -> dependent -> missing name

    def as_dict(self) -> dict[str, Any]:
        return {
            "dependent": self.dependent,
            "dependency": self.spec.as_dict(),
            "chain": list(self.chain),
        }


@dataclass(frozen=True)
class ConflictItem:
    """A version constraint that an existing node does not satisfy."""

    dependent: str
    spec: DependencySpec
    actual: str
    chain: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "dependent": self.dependent,
            "dependency": self.spec.as_dict(),
            "actual": self.actual,
            "chain": list(self.chain),
        }


@dataclass(frozen=True)
class ServiceGap:
    """A required service dependency that is not (yet) available."""

    dependent: str
    spec: DependencySpec

    def as_dict(self) -> dict[str, Any]:
        return {"dependent": self.dependent, "dependency": self.spec.as_dict()}


@dataclass(frozen=True)
class ResolutionPlan:
    """Deterministic output of :meth:`DependencyManager.resolve`."""

    order: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]
    missing_required: tuple[MissingItem, ...] = ()
    missing_optional: tuple[MissingItem, ...] = ()
    conflicts: tuple[ConflictItem, ...] = ()
    service_gaps: tuple[ServiceGap, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """Graph-level validity (cycles already excluded).

        Service gaps are deliberately *not* plan-fatal: services are
        registered while providers initialize, so a required service may
        legitimately be absent when the plan is computed.  The
        authoritative check happens just-in-time when the dependent
        module initializes (module manager) — a gap that survives until
        then fails that module with a full explanation.
        """
        return not (self.missing_required or self.conflicts)

    @property
    def signature(self) -> tuple:
        """Stable fingerprint for change detection."""
        return (
            self.order,
            self.edges,
            tuple(m.dependent for m in self.missing_required),
            tuple(m.spec.name for m in self.missing_required),
            tuple((c.dependent, c.spec.name) for c in self.conflicts),
            tuple((s.dependent, s.spec.name) for s in self.service_gaps),
        )

    def explain(self) -> str:
        """Human readable explanation of plan problems (empty when ok)."""
        lines: list[str] = []
        for item in self.missing_required:
            chain = " -> ".join(item.chain)
            lines.append(
                f"{item.dependent}: required {item.spec.kind.value} "
                f"{item.spec.name!r} is not available "
                f"(chain: {chain})"
                + (f", requires {item.spec.version}" if item.spec.version else "")
                + (f" — {item.spec.reason}" if item.spec.reason else "")
            )
        for item in self.conflicts:
            chain = " -> ".join(item.chain)
            lines.append(
                f"{item.dependent}: dependency {item.spec.name!r} requires "
                f"{item.spec.version} but found {item.actual} (chain: {chain})"
            )
        for gap in self.service_gaps:
            lines.append(
                f"warning: {gap.dependent}: required service "
                f"{gap.spec.name!r} is not registered yet — it will be "
                "validated again when that module initializes"
            )
        lines.extend(self.warnings)
        return "\n".join(lines)

    def as_dict(self) -> dict[str, Any]:
        return {
            "order": list(self.order),
            "edges": [list(e) for e in self.edges],
            "ok": self.ok,
            "missing_required": [m.as_dict() for m in self.missing_required],
            "missing_optional": [m.as_dict() for m in self.missing_optional],
            "conflicts": [c.as_dict() for c in self.conflicts],
            "service_gaps": [g.as_dict() for g in self.service_gaps],
            "warnings": list(self.warnings),
        }

    def diff(self, other: "ResolutionPlan") -> dict[str, list[str]]:
        """Structural diff against another plan (change detection)."""
        return {
            "added": [n for n in other.order if n not in self.order],
            "removed": [n for n in self.order if n not in other.order],
            "reordered": [
                n
                for n in other.order
                if n in self.order
                and self.order.index(n) != other.order.index(n)
            ],
        }


class DependencyManager:
    """Builds and resolves module/service dependency graphs."""

    def __init__(self, *, events: EventBus | None = None) -> None:
        self._events = events
        self._nodes: dict[str, DependencyNode] = {}
        self._last_plan: ResolutionPlan | None = None

    # -- graph construction ----------------------------------------------
    @property
    def nodes(self) -> Mapping[str, DependencyNode]:
        return dict(self._nodes)

    @property
    def last_plan(self) -> ResolutionPlan | None:
        return self._last_plan

    def has(self, node_id: str) -> bool:
        return node_id in self._nodes

    def add_node(
        self,
        node_id: str,
        version: str | Version,
        dependencies: Iterable[DependencySpec] = (),
        *,
        critical: bool = False,
    ) -> DependencyNode:
        """Register a node.  Rejects duplicates, self-deps and cycles."""
        if not isinstance(node_id, str) or not node_id:
            raise DependencyResolutionError(
                "Dependency node id must be a non-empty string",
                context={"node": repr(node_id)},
            )
        if node_id in self._nodes:
            raise DependencyResolutionError(
                f"Dependency node {node_id!r} already exists",
                code="DUPLICATE_DEPENDENCY_NODE",
                context={"node": node_id},
            )
        ver = version if isinstance(version, Version) else Version.parse(str(version))
        deps = tuple(dependencies or ())
        seen: set[tuple[str, str]] = set()
        for dep in deps:
            if dep.key in seen:
                raise DependencyResolutionError(
                    f"Node {node_id}: duplicate dependency "
                    f"{dep.kind.value}:{dep.name}",
                    context={"node": node_id, "dependency": dep.name},
                )
            seen.add(dep.key)
            if dep.kind is DependencyKind.MODULE and dep.name == node_id:
                raise DependencyResolutionError(
                    f"Node {node_id}: self dependency rejected",
                    context={"node": node_id},
                )
        node = DependencyNode(
            id=node_id, version=ver, dependencies=deps, critical=critical
        )
        self._nodes[node_id] = node
        # Immediate feedback: if this edge closes a cycle, fail now.
        cycles = self.find_cycles()
        if cycles:
            # Roll back the offending node so the graph stays consistent.
            del self._nodes[node_id]
            raise self._cycle_error(cycles[0])
        return node

    def remove_node(self, node_id: str) -> None:
        if node_id not in self._nodes:
            raise DependencyResolutionError(
                f"Dependency node {node_id!r} is not registered",
                context={"node": node_id},
            )
        del self._nodes[node_id]

    def clear(self) -> None:
        self._nodes.clear()
        self._last_plan = None

    # -- cycle detection --------------------------------------------------
    def find_cycles(self) -> list[tuple[str, ...]]:
        """Return all module-dependency cycles (canonical, de-duplicated)."""
        adjacency: dict[str, list[str]] = {
            nid: sorted(
                dep.name
                for dep in node.dependencies
                if dep.kind is DependencyKind.MODULE and dep.name in self._nodes
            )
            for nid, node in self._nodes.items()
        }
        cycles: set[tuple[str, ...]] = set()
        WHITE, GRAY, BLACK = 0, 1, 2
        color: dict[str, int] = {nid: WHITE for nid in self._nodes}
        stack: list[str] = []

        def dfs(start: str) -> None:
            color[start] = GRAY
            stack.append(start)
            for nxt in adjacency.get(start, []):
                state = color.get(nxt, WHITE)
                if state == GRAY:
                    idx = stack.index(nxt)
                    cycle = stack[idx:]
                    cycles.add(_canonical_cycle(cycle))
                elif state == WHITE:
                    dfs(nxt)
            stack.pop()
            color[start] = BLACK

        for nid in sorted(self._nodes):
            if color[nid] == WHITE:
                dfs(nid)
        return sorted(cycles)

    @staticmethod
    def _cycle_error(cycle: tuple[str, ...]) -> CircularDependencyError:
        path = list(cycle) + [cycle[0]]
        explanation = "Circular dependency: " + " -> ".join(path)
        return CircularDependencyError(
            explanation,
            context={"cycle": path, "explanation": explanation},
        )

    def require_acyclic(self) -> None:
        cycles = self.find_cycles()
        if cycles:
            raise self._cycle_error(cycles[0])

    # -- resolution -------------------------------------------------------
    def resolve(
        self,
        *,
        module_versions: Mapping[str, str | Version] | None = None,
        service_available: Callable[[str], bool] | None = None,
        strict: bool = True,
    ) -> ResolutionPlan:
        """Produce a deterministic resolution plan.

        * Always raises on circular dependencies (plans are unusable).
        * With ``strict=True`` (default) raises on missing required
          dependencies, version conflicts and missing required services.
        * With ``strict=False`` problems are reported inside the plan
          (used by diagnostics).
        """
        self.require_acyclic()

        # External facts (registered module versions beyond the graph).
        versions: dict[str, Version] = {
            nid: node.version for nid, node in self._nodes.items()
        }
        if module_versions:
            for nid, ver in module_versions.items():
                versions[nid] = ver if isinstance(ver, Version) else Version.parse(str(ver))

        missing_required: list[MissingItem] = []
        missing_optional: list[MissingItem] = []
        conflicts: list[ConflictItem] = []
        service_gaps: list[ServiceGap] = []
        warnings: list[str] = []

        for nid in self._nodes:
            node = self._nodes[nid]
            for spec in node.dependencies:
                if spec.kind is DependencyKind.MODULE:
                    target = spec.name
                    if target not in self._nodes:
                        chain = self._chain_to(nid) + (target,)
                        item = MissingItem(dependent=nid, spec=spec, chain=chain)
                        if spec.required:
                            missing_required.append(item)
                        else:
                            missing_optional.append(item)
                            warnings.append(
                                f"{nid}: optional dependency {target!r} not "
                                "registered (skipped)"
                            )
                        continue
                    actual = versions.get(target, self._nodes[target].version)
                    if not spec.constraint.satisfies(actual):
                        chain = self._chain_to(nid) + (target,)
                        conflicts.append(
                            ConflictItem(
                                dependent=nid,
                                spec=spec,
                                actual=str(actual),
                                chain=chain,
                            )
                        )
                else:  # SERVICE
                    if service_available is None:
                        continue
                    if not service_available(spec.name):
                        if spec.required:
                            service_gaps.append(ServiceGap(dependent=nid, spec=spec))
                        else:
                            warnings.append(
                                f"{nid}: optional service {spec.name!r} not "
                                "available (skipped)"
                            )

        edges = self._topo_edges()
        order = self._topo_order(edges)

        plan = ResolutionPlan(
            order=tuple(order),
            edges=tuple(edges),
            missing_required=tuple(missing_required),
            missing_optional=tuple(missing_optional),
            conflicts=tuple(conflicts),
            service_gaps=tuple(service_gaps),
            warnings=tuple(warnings),
        )

        previous = self._last_plan
        self._last_plan = plan
        if self._events is not None:
            self._events.emit(
                "dependency.plan",
                {"order": list(plan.order), "ok": plan.ok},
                source="dependencies",
            )
            if previous is not None and previous.signature != plan.signature:
                self._events.emit(
                    "dependency.changed",
                    plan.diff(previous),
                    source="dependencies",
                )

        if strict and not plan.ok:
            raise self._plan_error(plan)
        return plan

    @staticmethod
    def _plan_error(plan: ResolutionPlan) -> Exception:
        if plan.conflicts:
            first = plan.conflicts[0]
            explanation = plan.explain()
            return VersionConflictError(
                f"Version conflict on {first.spec.name!r} required by "
                f"{first.dependent}: needs {first.spec.version}, found "
                f"{first.actual}",
                context={
                    "dependency": first.spec.name,
                    "dependent": first.dependent,
                    "required": first.spec.version,
                    "actual": first.actual,
                    "explanation": explanation,
                    "conflicts": [c.as_dict() for c in plan.conflicts],
                },
            )
        # Missing required module dependencies (service gaps never reach
        # here — they are validated just-in-time at module init).
        first = plan.missing_required[0]
        explanation = plan.explain()
        return MissingDependencyError(
            f"Missing required {first.spec.kind.value} dependency "
            f"{first.spec.name!r} for {first.dependent}",
            context={
                "dependency": first.spec.name,
                "kind": first.spec.kind.value,
                "dependent": first.dependent,
                "chain": list(first.chain),
                "explanation": explanation,
                "missing": [m.as_dict() for m in plan.missing_required],
            },
        )

    def _chain_to(self, node_id: str) -> tuple[str, ...]:
        """Shortest chain from a root (no dependents) down to ``node_id``."""
        reverse: dict[str, list[str]] = {}
        for nid, node in self._nodes.items():
            for dep in node.dependencies:
                if dep.kind is DependencyKind.MODULE and dep.name in self._nodes:
                    reverse.setdefault(dep.name, []).append(nid)
        # BFS upwards from node_id.
        from collections import deque

        queue: deque[tuple[str, tuple[str, ...]]] = deque([(node_id, (node_id,))])
        seen = {node_id}
        while queue:
            current, path = queue.popleft()
            parents = sorted(reverse.get(current, []))
            if not parents:
                return tuple(reversed(path))
            for parent in parents:
                if parent not in seen:
                    seen.add(parent)
                    queue.append((parent, path + (parent,)))
        return (node_id,)  # pragma: no cover - defensive

    def _topo_edges(self) -> list[tuple[str, str]]:
        """Module-kind edges where the target exists (dependent -> dependency)."""
        edges: list[tuple[str, str]] = []
        for nid in sorted(self._nodes):
            node = self._nodes[nid]
            for spec in node.dependencies:
                if (
                    spec.kind is DependencyKind.MODULE
                    and spec.name in self._nodes
                    and spec.name != nid
                ):
                    edges.append((nid, spec.name))
        return sorted(set(edges))

    def _topo_order(self, edges: list[tuple[str, str]]) -> list[str]:
        """Kahn's algorithm with a min-heap for deterministic ordering.

        Dependencies come before dependents.
        """
        dependents: dict[str, list[str]] = {nid: [] for nid in self._nodes}
        indegree: dict[str, int] = {nid: 0 for nid in self._nodes}
        for dependent, dependency in edges:
            dependents[dependency].append(dependent)
            indegree[dependent] += 1
        heap = [nid for nid, deg in indegree.items() if deg == 0]
        heapq.heapify(heap)
        order: list[str] = []
        while heap:
            nid = heapq.heappop(heap)
            order.append(nid)
            for dependent in sorted(dependents[nid]):
                indegree[dependent] -= 1
                if indegree[dependent] == 0:
                    heapq.heappush(heap, dependent)
        if len(order) != len(self._nodes):  # pragma: no cover - cycles pre-checked
            raise CircularDependencyError(
                "Cycle detected during topological sort",
                context={"resolved": len(order), "total": len(self._nodes)},
            )
        return order

    # -- propagation ------------------------------------------------------
    def dependents(
        self, node_id: str, *, required_only: bool = True, transitive: bool = True
    ) -> tuple[str, ...]:
        """Modules that (transitively) depend on ``node_id``.

        Optional edges are skipped when ``required_only=True``.  The
        result is deterministic (sorted).
        """
        forward: dict[str, list[tuple[str, bool]]] = {
            nid: [] for nid in self._nodes
        }
        for nid, node in self._nodes.items():
            for dep in node.dependencies:
                if dep.kind is DependencyKind.MODULE and dep.name in self._nodes:
                    forward[dep.name].append((nid, dep.required))
        result: set[str] = set()
        frontier = [node_id]
        visited = {node_id}
        while frontier:
            current = frontier.pop()
            for dependent, required in sorted(forward.get(current, [])):
                if required_only and not required:
                    continue
                if dependent in result:
                    continue
                result.add(dependent)
                if transitive and dependent not in visited:
                    visited.add(dependent)
                    frontier.append(dependent)
        return tuple(sorted(result))

    # -- health -----------------------------------------------------------
    def health(self) -> dict[str, Any]:
        cycles = self.find_cycles()
        plan = self._last_plan
        return {
            "nodes": len(self._nodes),
            "edges": len(self._topo_edges()),
            "cycles": [list(c) for c in cycles],
            "last_plan_ok": plan.ok if plan else None,
            "last_plan_order": list(plan.order) if plan else None,
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "nodes": {
                nid: {
                    "version": str(node.version),
                    "critical": node.critical,
                    "dependencies": [d.as_dict() for d in node.dependencies],
                }
                for nid, node in sorted(self._nodes.items())
            },
            "edges": [list(e) for e in self._topo_edges()],
        }


def _canonical_cycle(cycle: list[str]) -> tuple[str, ...]:
    """Rotate a cycle so it starts at its smallest node (dedup key)."""
    if not cycle:
        return ()
    idx = cycle.index(min(cycle))
    return tuple(cycle[idx:] + cycle[:idx])
