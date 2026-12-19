"""Source identity, reliability and dependency intelligence.

Reliability is transparent: ten dimensions evaluated independently,
component scores always visible, measured vs assigned data labelled,
missing evaluation exposed as ``unassessed`` — never an opaque number
presented as objective truth.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Mapping

from .errors import SourceNotFoundError, SourceValidationError
from .models import SourceProfile, iso, now_utc, parse_timestamp
from .store import EvidenceStore
from .types import (
    IndependenceState,
    ReliabilityDimension,
    ReliabilityKind,
)

__all__ = [
    "SourceRegistry",
    "SourceReliabilityService",
    "SourceDependencyService",
    "ReliabilityReport",
    "RELIABILITY_METHODOLOGY",
]

#: Documented methodology — surfaced with every report so a score is
#: never mistaken for a measurement of objective truth.
RELIABILITY_METHODOLOGY = (
    "Ten independent dimensions (authenticity, authority, directness, "
    "traceability, historical_accuracy, timeliness, completeness, "
    "methodological_transparency, independence, relevance). Each "
    "dimension holds its own observations with kind=measured|assigned|"
    "unassessed. The overall value is the observation-weighted mean of "
    "assessed dimensions only; when fewer than the policy minimum are "
    "assessed the overall is None. Missing data is exposed, never "
    "imputed. Scoring version is part of every report."
)

SCORING_VERSION = "1.0"

_Emit = Callable[[str, Mapping[str, Any]], None] | None


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------

class SourceRegistry:
    """Create/lookup :class:`SourceProfile` records."""

    def __init__(
        self,
        store: EvidenceStore,
        *,
        emit: _Emit = None,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._store = store
        self._emit = emit
        self._clock = clock

    def register(
        self,
        source_id: str,
        *,
        source_type: str = "unknown",
        organization: str | None = None,
        official: bool | None = None,
        primary: bool | None = None,
        owner: str | None = None,
        upstream_source_ids: tuple[str, ...] | list[str] = (),
        categories: tuple[str, ...] | list[str] = (),
        publication_behavior: str | None = None,
        limitations: tuple[str, ...] | list[str] = (),
        notes: tuple[str, ...] | list[str] = (),
        replace: bool = False,
    ) -> SourceProfile:
        """Register (or update) a source profile.

        Re-registering with identical content is a no-op; changed
        content bumps ``metadata_version``.
        """
        existing = self._store.get_source(source_id)
        if existing is not None and not replace:
            same = (
                existing.source_type == source_type
                and existing.organization == organization
                and existing.official == official
                and existing.primary == primary
                and existing.owner == owner
                and tuple(existing.upstream_source_ids)
                == tuple(upstream_source_ids)
                and tuple(existing.categories) == tuple(categories)
                and existing.publication_behavior == publication_behavior
                and tuple(existing.limitations) == tuple(limitations)
            )
            if same:
                return existing
        now = self._clock()
        profile = SourceProfile(
            source_id=source_id,
            source_type=source_type,
            organization=organization,
            official=official,
            primary=primary,
            owner=owner,
            upstream_source_ids=tuple(upstream_source_ids),
            categories=tuple(categories),
            publication_behavior=publication_behavior,
            limitations=tuple(limitations),
            notes=tuple(notes),
            metadata_version=(existing.metadata_version + 1
                              if existing else 1),
            created_at=existing.created_at if existing else now,
            updated_at=now,
        )
        self._store.put_source(profile)
        if self._emit:
            self._emit("source.registered", {
                "source_id": source_id,
                "metadata_version": profile.metadata_version,
            })
        return profile

    def get(self, source_id: str) -> SourceProfile:
        profile = self._store.get_source(source_id)
        if profile is None:
            raise SourceNotFoundError(
                f"unknown source {source_id!r}",
                context={"source_id": source_id})
        return profile

    def try_get(self, source_id: str) -> SourceProfile | None:
        return self._store.get_source(source_id)

    def ids(self) -> list[str]:
        return [p.source_id for p in self._store.list_sources()]

    def list(self, *, limit: int = 500) -> list[SourceProfile]:
        return self._store.list_sources(limit=limit)

    def ensure(
        self, source_id: str, *, source_type: str = "unknown"
    ) -> SourceProfile:
        """Get-or-create a minimal profile (unknowns stay unknown)."""
        existing = self.try_get(source_id)
        if existing is not None:
            return existing
        return self.register(source_id, source_type=source_type)


# ---------------------------------------------------------------------------
# reliability
# ---------------------------------------------------------------------------

class ReliabilityReport:
    """Transparent per-dimension reliability evaluation."""

    __slots__ = ("source_id", "scoring_version", "dimensions",
                 "unassessed", "overall", "methodology", "notes")

    def __init__(
        self,
        source_id: str,
        dimensions: Mapping[str, Mapping[str, Any]],
        unassessed: list[str],
        overall: float | None,
        *,
        notes: list[str] | None = None,
    ) -> None:
        self.source_id = source_id
        self.scoring_version = SCORING_VERSION
        self.dimensions = dict(dimensions)
        self.unassessed = list(unassessed)
        self.overall = overall
        self.methodology = RELIABILITY_METHODOLOGY
        self.notes = list(notes or [])

    def dimension(self, dim: ReliabilityDimension | str) -> Mapping[str, Any]:
        key = dim.value if isinstance(dim, ReliabilityDimension) else dim
        return self.dimensions.get(key, {
            "value": None, "kind": ReliabilityKind.UNASSESSED.value,
            "observations": 0, "note": "no observations"})

    @property
    def assessed_count(self) -> int:
        return sum(1 for d in self.dimensions.values()
                   if d.get("value") is not None)

    @property
    def measured_count(self) -> int:
        return sum(1 for d in self.dimensions.values()
                   if d.get("kind") == ReliabilityKind.MEASURED.value)

    @property
    def assigned_count(self) -> int:
        return sum(1 for d in self.dimensions.values()
                   if d.get("kind") == ReliabilityKind.ASSIGNED.value)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "scoring_version": self.scoring_version,
            "dimensions": {k: dict(v) for k, v in self.dimensions.items()},
            "assessed_count": self.assessed_count,
            "measured_count": self.measured_count,
            "assigned_count": self.assigned_count,
            "unassessed": list(self.unassessed),
            "overall": self.overall,
            "methodology": self.methodology,
            "notes": list(self.notes),
        }


class SourceReliabilityService:
    """Records observations per dimension; produces explainable reports."""

    def __init__(
        self,
        registry: SourceRegistry,
        store: EvidenceStore,
        *,
        emit: _Emit = None,
        clock: Callable[[], datetime] = now_utc,
        min_assessed_dimensions: int = 3,
    ) -> None:
        self._registry = registry
        self._store = store
        self._emit = emit
        self._clock = clock
        self._min_assessed = max(1, int(min_assessed_dimensions))

    # -- observations ------------------------------------------------------
    def observe(
        self,
        source_id: str,
        dimension: ReliabilityDimension | str,
        *,
        value: float | None,
        kind: ReliabilityKind | str = ReliabilityKind.MEASURED,
        note: str = "",
        observed_at: datetime | str | None = None,
    ) -> str:
        """Record one observation for one dimension.

        ``value=None`` with ``kind=unassessed`` explicitly records that
        a dimension has no data (exposed in reports, never imputed).
        """
        self._registry.ensure(source_id)
        dim = (dimension.value if isinstance(dimension, ReliabilityDimension)
               else str(dimension))
        try:
            ReliabilityDimension(dim)
        except ValueError as exc:
            raise SourceValidationError(
                f"unknown reliability dimension {dim!r}",
                context={"source_id": source_id,
                         "dimension": dim}) from exc
        k = kind.value if isinstance(kind, ReliabilityKind) else str(kind)
        if k not in {m.value for m in ReliabilityKind}:
            raise SourceValidationError(
                f"unknown reliability kind {k!r}",
                context={"source_id": source_id})
        if value is not None:
            if not isinstance(value, (int, float)) or not (0.0 <= value <= 1.0):
                raise SourceValidationError(
                    "reliability value must be within [0, 1] or None",
                    context={"source_id": source_id, "value": repr(value)})
            value = round(float(value), 2)  # avoid false precision
        at = (parse_timestamp(observed_at, field_name="observed_at")
              if observed_at is not None else self._clock())
        obs_id = self._store.add_reliability_obs(
            source_id, dim,
            value=None if value is None else f"{value:.2f}",
            kind=k, note=str(note)[:500], observed_at=iso(at) or "")
        if self._emit:
            self._emit("source.reliability_updated", {
                "source_id": source_id, "dimension": dim,
                "kind": k, "value": value,
            })
        return obs_id

    def record_verification_outcome(
        self, source_id: str, *, agreed: bool, note: str = ""
    ) -> str:
        """Measured historical-accuracy observation from real outcomes."""
        current = self._latest_value(
            source_id, ReliabilityDimension.HISTORICAL_ACCURACY)
        n = self._observation_count(
            source_id, ReliabilityDimension.HISTORICAL_ACCURACY)
        if current is None:
            new = 1.0 if agreed else 0.0
        else:
            new = round((current * n + (1.0 if agreed else 0.0)) / (n + 1), 2)
        return self.observe(
            source_id, ReliabilityDimension.HISTORICAL_ACCURACY,
            value=new, kind=ReliabilityKind.MEASURED,
            note=note or ("agreed" if agreed else "disagreed"))

    def _observation_rows(
        self, source_id: str, dimension: ReliabilityDimension
    ) -> list[dict[str, Any]]:
        return self._store.reliability_obs(source_id, dimension.value)

    def _latest_value(
        self, source_id: str, dimension: ReliabilityDimension
    ) -> float | None:
        rows = self._observation_rows(source_id, dimension)
        for row in reversed(rows):  # rows sorted by observed_at asc
            if row.get("value") not in (None, ""):
                try:
                    return float(row["value"])
                except (TypeError, ValueError):
                    continue
        return None

    def _observation_count(
        self, source_id: str, dimension: ReliabilityDimension
    ) -> int:
        return len([r for r in self._observation_rows(source_id, dimension)
                    if r.get("value") not in (None, "")])

    def history(
        self, source_id: str, dimension: ReliabilityDimension | str | None = None
    ) -> list[dict[str, Any]]:
        dim = (dimension.value if isinstance(dimension, ReliabilityDimension)
               else dimension)
        return self._store.reliability_obs(source_id, dim)

    # -- evaluation --------------------------------------------------------
    def evaluate(
        self, source_id: str, *, relevance_hint: float | None = None
    ) -> ReliabilityReport:
        """Independent per-dimension evaluation with visible components."""
        self._registry.ensure(source_id)
        dimensions: dict[str, dict[str, Any]] = {}
        unassessed: list[str] = []
        weighted_sum = 0.0
        weight_total = 0.0
        notes: list[str] = []

        for dim in ReliabilityDimension:
            rows = self._observation_rows(source_id, dim)
            measured = [r for r in rows
                        if r.get("kind") == ReliabilityKind.MEASURED.value]
            assigned = [r for r in rows
                        if r.get("kind") == ReliabilityKind.ASSIGNED.value]
            # latest wins within a kind; measured preferred over assigned
            value: float | None = None
            kind = ReliabilityKind.UNASSESSED
            note = "no observations"
            if measured:
                last = measured[-1]
                if last.get("value") not in (None, ""):
                    value = float(last["value"])
                    kind = ReliabilityKind.MEASURED
                    note = last.get("note") or ""
            elif assigned:
                last = assigned[-1]
                if last.get("value") not in (None, ""):
                    value = float(last["value"])
                    kind = ReliabilityKind.ASSIGNED
                    note = last.get("note") or ""
            elif rows:
                note = rows[-1].get("note") or "explicitly unassessed"

            # relevance can be supplied per-evaluation (claim context)
            if (dim is ReliabilityDimension.RELEVANCE
                    and value is None and relevance_hint is not None):
                value = round(float(relevance_hint), 2)
                kind = ReliabilityKind.ASSIGNED
                note = "relevance supplied by evaluation context"

            if value is None:
                unassessed.append(dim.value)
            else:
                # weight: measured observations count double assigned —
                # documented in RELIABILITY_METHODOLOGY
                w = 2.0 if kind is ReliabilityKind.MEASURED else 1.0
                weighted_sum += value * w
                weight_total += w

            dimensions[dim.value] = {
                "value": value,
                "kind": kind.value,
                "observations": len(rows),
                "measured_observations": len(measured),
                "assigned_observations": len(assigned),
                "note": note,
            }

        overall: float | None = None
        assessed = len(ReliabilityDimension) - len(unassessed)
        if assessed >= self._min_assessed and weight_total > 0:
            overall = round(weighted_sum / weight_total, 2)
        elif assessed < self._min_assessed:
            notes.append(
                f"overall withheld: only {assessed} of "
                f"{len(ReliabilityDimension)} dimensions assessed "
                f"(minimum {self._min_assessed})")

        return ReliabilityReport(
            source_id, dimensions, unassessed, overall, notes=notes)


# ---------------------------------------------------------------------------
# dependencies / independence
# ---------------------------------------------------------------------------

class SourceDependencyService:
    """Shared-upstream mapping and honest pairwise independence.

    Five copies of one report are never five confirmations; unknown
    dependencies stay explicitly ``UNKNOWN`` — independence is only
    claimed when positively established.
    """

    def __init__(
        self,
        registry: SourceRegistry,
        store: EvidenceStore,
        *,
        emit: _Emit = None,
        clock: Callable[[], datetime] = now_utc,
        max_depth: int = 8,
    ) -> None:
        self._registry = registry
        self._store = store
        self._emit = emit
        self._clock = clock
        self._max_depth = max(1, int(max_depth))

    def declare(
        self,
        source_id: str,
        upstream_id: str,
        *,
        confidence: float = 1.0,
        basis: str = "declared",
    ) -> bool:
        """Declare that ``source_id`` reproduces content from ``upstream_id``."""
        if source_id == upstream_id:
            raise SourceValidationError(
                "a source cannot be its own upstream",
                context={"source_id": source_id})
        if not isinstance(confidence, (int, float)) or not (0 < confidence <= 1):
            raise SourceValidationError(
                "confidence must be within (0, 1]",
                context={"confidence": repr(confidence)})
        self._registry.ensure(source_id)
        self._registry.ensure(upstream_id)
        at = iso(self._clock()) or ""
        written = self._store.add_source_dep(
            source_id, upstream_id,
            confidence=f"{float(confidence):.2f}",
            basis=str(basis)[:200], observed_at=at)
        # sibling copies share an upstream edge in the graph too
        if written and self._emit:
            self._emit("source.dependency_declared", {
                "source_id": source_id, "upstream_id": upstream_id,
                "basis": basis,
            })
        return written

    def upstream(self, source_id: str, *, depth: int | None = None
                 ) -> dict[str, Any]:
        """Walk declared upstreams with cycle protection."""
        max_depth = self._max_depth if depth is None else max(
            1, min(int(depth), self._max_depth))
        seen: set[str] = {source_id}
        frontier = [source_id]
        levels: dict[str, int] = {source_id: 0}
        truncated = False
        for d in range(1, max_depth + 1):
            nxt: list[str] = []
            for sid in frontier:
                for dep in self._store.source_deps(sid):
                    up = dep["upstream_id"]
                    if up in seen:
                        continue  # cycle / diamond — already reachable
                    seen.add(up)
                    levels[up] = d
                    nxt.append(up)
            if not nxt:
                break
            if d == max_depth:
                # one more hop would exist → record truncation honestly
                for sid in nxt:
                    if self._store.source_deps(sid):
                        truncated = True
            frontier = nxt
        return {
            "source_id": source_id,
            "upstream": sorted(seen - {source_id}),
            "levels": levels,
            "depth": max(levels.values()) if levels else 0,
            "truncated": truncated,
            "cycle_free": True,
        }

    def shared_upstream(self, a: str, b: str) -> dict[str, Any]:
        """Find common upstreams; report UNKNOWN when not established."""
        if a == b:
            return {
                "state": IndependenceState.SAME_SOURCE.value,
                "shared": [], "basis": "identical source ids",
            }
        rows_a = self._store.source_deps(a)
        rows_b = self._store.source_deps(b)
        if not rows_a or not rows_b:
            return {
                "state": IndependenceState.UNKNOWN.value,
                "shared": [],
                "basis": ("no declared upstream dependencies for "
                          + ("both sources" if not rows_a and not rows_b
                             else "one of the sources")
                          + " — independence not established"),
            }
        up_a = {r["upstream_id"] for r in rows_a}
        up_b = {r["upstream_id"] for r in rows_b}
        # include transitive one level further for common grandparents
        for src, acc in ((a, up_a), (b, up_b)):
            for u in list(acc):
                for dep in self._store.source_deps(u):
                    acc.add(dep["upstream_id"])
        shared = sorted(up_a & up_b)
        if shared:
            return {
                "state": IndependenceState.SHARED_UPSTREAM.value,
                "shared": shared,
                "basis": "common declared upstream origin(s)",
            }
        return {
            "state": IndependenceState.UNKNOWN.value,
            "shared": [],
            "basis": ("upstreams declared but disjoint — independence "
                      "still not positively established"),
        }

    def declare_independent(self, a: str, b: str, *, basis: str) -> None:
        """Positively establish pairwise independence (rare, sourced)."""
        if a == b:
            raise SourceValidationError(
                "a source cannot be independent from itself")
        if not basis:
            raise SourceValidationError(
                "declaring independence requires a documented basis")
        self._registry.ensure(a)
        self._registry.ensure(b)
        self._store.upsert_independence(
            a, b, state=IndependenceState.INDEPENDENT.value,
            basis=str(basis)[:300], shared=[],
            observed_at=iso(self._clock()) or "")
        if self._emit:
            self._emit("source.independence_declared", {
                "source_a": a, "source_b": b, "basis": basis})

    def assess_pair(self, a: str, b: str) -> dict[str, Any]:
        """Three-valued pairwise assessment (never over-claimed)."""
        if a == b:
            return {
                "state": IndependenceState.SAME_SOURCE.value,
                "shared": [], "basis": "identical source ids",
            }
        for row in self._store.independence_rows():
            pair = {row["source_a"], row["source_b"]}
            if pair == {a, b}:
                if row["state"] == IndependenceState.INDEPENDENT.value:
                    return {
                        "state": IndependenceState.INDEPENDENT.value,
                        "shared": [],
                        "basis": row.get("basis")
                        or "positive independence declaration",
                    }
                if row["state"] == IndependenceState.SHARED_UPSTREAM.value:
                    return {
                        "state": IndependenceState.SHARED_UPSTREAM.value,
                        "shared": list(row.get("shared") or []),
                        "basis": row.get("basis") or "",
                    }
        return self.shared_upstream(a, b)

    def assess_group(self, source_ids: list[str] | tuple[str, ...]
                     ) -> dict[str, Any]:
        """Pairwise matrix + honest aggregate corroboration counts."""
        ids = sorted(set(source_ids))
        pairs: dict[str, dict[str, Any]] = {}
        independent = shared = unknown = same = 0
        for i, x in enumerate(ids):
            for y in ids[i + 1:]:
                result = self.assess_pair(x, y)
                pairs[f"{x}|{y}"] = result
                st = result["state"]
                if st == IndependenceState.INDEPENDENT.value:
                    independent += 1
                elif st == IndependenceState.SHARED_UPSTREAM.value:
                    shared += 1
                elif st == IndependenceState.SAME_SOURCE.value:
                    same += 1
                else:
                    unknown += 1
        return {
            "sources": ids,
            "pairs": pairs,
            "independent_pairs": independent,
            "shared_upstream_pairs": shared,
            "same_source_pairs": same,
            "unknown_pairs": unknown,
            "established_independent_sources": (
                independent + same if ids else 0),
            "note": (
                "only positively established independence counts as "
                "corroboration; unknown pairs are not assumed independent"
            ),
        }

    def independence_value(self, source_ids: list[str] | tuple[str, ...]
                           ) -> tuple[float | None, str]:
        """Dimension value for confidence: established pairs / total.

        Returns ``(None, note)`` when no pair has been assessed.
        """
        group = self.assess_group(list(source_ids))
        total = (len(ids) * (len(ids) - 1)) // 2 if (
            ids := list(source_ids)) else 0
        if total == 0:
            return None, "single source — no pairwise independence data"
        established = group["independent_pairs"] + group["same_source_pairs"]
        if established == 0 and group["shared_upstream_pairs"] == 0:
            return None, (
                f"no pair assessed ({group['unknown_pairs']} unknown) — "
                "independence not established")
        # shared-upstream pairs actively reduce the value; unknown pairs
        # stay exposed in the note rather than counted as independent
        value = round(established / total, 2)
        note = (
            f"{established}/{total} pairs established independent; "
            f"{group['shared_upstream_pairs']} shared-upstream; "
            f"{group['unknown_pairs']} unknown (not counted as independent)"
        )
        return value, note
