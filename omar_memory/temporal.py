"""Historical reconstruction — valid time vs system time, snapshots,
no look-ahead.

Two temporal dimensions:

* **valid time** — when the fact/relationship/event was true or
  applicable (``valid_from``/``valid_to``/``occurred_at``);
* **system time** — when the system learned or recorded it
  (``recorded_at``/``created_at``).

An as-of query can never surface information recorded after the
evaluation instant (structural filter, not post-hoc hope).
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .errors import TemporalMemoryError
from .models import (
    KnowledgeEntity,
    KnowledgeFact,
    KnowledgeRelationship,
    KnowledgeSnapshot,
    content_hash,
    iso,
    utcnow_iso,
)
from .store import MemoryStore
from .types import TemporalMode


class TemporalMemoryService:
    """As-of queries, snapshots and change detection for knowledge."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda t, p: None)

    # ------------------------------------------------------------------
    @staticmethod
    def _normalize_at(at: str) -> str:
        out = iso(at, field_name="at")
        if out is None:
            raise TemporalMemoryError("as-of timestamp required")
        return out

    # ------------------------------------------------------------------
    def entity_as_of(self, entity_id: str, at: str,
                     *, mode: TemporalMode | str = TemporalMode.SYSTEM_TIME
                     ) -> dict[str, Any]:
        """What did we know about this entity at ``at``?"""
        when = self._normalize_at(at)
        m = mode if isinstance(mode, TemporalMode) \
            else TemporalMode.coerce(str(mode))
        ent = self._store.get_entity(entity_id)
        if ent is None:
            raise TemporalMemoryError(
                f"entity not found: {entity_id}",
                context={"entity_id": entity_id})
        known = (ent.created_at <= when) if m is TemporalMode.SYSTEM_TIME \
            else True   # entity existence is system-recorded; valid
        # time for identity = always "valid once created"
        facts = self.facts_as_of(entity_id, at=when, mode=m)
        rels = self.relationships_as_of(entity_id, at=when, mode=m)
        return {
            "entity_id": entity_id,
            "entity_known": known,
            "entity_version_at": ent.version if known else None,
            "as_of": when, "mode": m.value,
            "facts": [f.as_dict() for f in facts],
            "relationships": [r.as_dict() for r in rels],
            "fact_count": len(facts),
            "relationship_count": len(rels),
        }

    def facts_as_of(self, subject_id: str, *, at: str,
                    mode: TemporalMode | str = TemporalMode.SYSTEM_TIME
                    ) -> list[KnowledgeFact]:
        when = self._normalize_at(at)
        m = mode if isinstance(mode, TemporalMode) \
            else TemporalMode.coerce(str(mode))
        rows = self._store.list_facts(subject_id=subject_id,
                                      status=None, limit=500)
        out = []
        for f in rows:
            if m is TemporalMode.SYSTEM_TIME:
                # look-ahead guard: recorded after `at` → invisible
                if f.recorded_at > when:
                    continue
            else:
                # valid time: true at `at` AND already recorded
                if f.recorded_at > when:
                    continue
                if not f.is_valid_at(when):
                    continue
            out.append(f)
        out.sort(key=lambda f: (f.predicate, f.fact_id))
        return out

    def relationships_as_of(self, object_id: str, *, at: str,
                            mode: TemporalMode | str =
                            TemporalMode.SYSTEM_TIME
                            ) -> list[KnowledgeRelationship]:
        when = self._normalize_at(at)
        m = mode if isinstance(mode, TemporalMode) \
            else TemporalMode.coerce(str(mode))
        rels: list[KnowledgeRelationship] = []
        for direction in ("from", "to"):
            kwargs = ({"from_id": object_id} if direction == "from"
                      else {"to_id": object_id})
            rels.extend(self._store.list_relationships(
                status=None, limit=200, **kwargs))
        out = []
        for r in rels:
            if m is TemporalMode.SYSTEM_TIME:
                if r.created_at > when:
                    continue
            else:
                if r.created_at > when:
                    continue
                if not r.is_valid_at(when):
                    continue
            out.append(r)
        out.sort(key=lambda r: (r.rel_type, r.rel_id))
        return out

    def analyses_as_of(self, subject_id: str, *, at: str
                       ) -> list[Any]:
        when = self._normalize_at(at)
        rows = self._store.list_analyses(subject_id=subject_id,
                                         limit=200)
        return [a for a in rows if a.evaluated_at <= when]

    # ------------------------------------------------------------------
    def snapshot(self, scope: str, subject: str | None, at: str, *,
                 mode: TemporalMode | str = TemporalMode.SYSTEM_TIME
                 ) -> tuple[KnowledgeSnapshot, bool]:
        """Idempotent reproducible as-of snapshot."""
        when = self._normalize_at(at)
        m = mode if isinstance(mode, TemporalMode) \
            else TemporalMode.coerce(str(mode))
        rows: list[Mapping[str, Any]] = []
        if scope == "entity" and subject:
            view = self.entity_as_of(subject, when, mode=m)
            rows = [{"kind": "entity", "id": subject,
                     "known": view["entity_known"]}]
            rows += [{"kind": "fact", "id": f["fact_id"],
                      "predicate": f["predicate"],
                      "value": f["object_value"],
                      "recorded_at": f["recorded_at"]}
                     for f in view["facts"]]
            rows += [{"kind": "relationship", "id": r["rel_id"],
                      "rel_type": r["rel_type"]}
                     for r in view["relationships"]]
        elif scope == "facts" and subject:
            rows = [{"kind": "fact", "id": f.fact_id,
                     "predicate": f.predicate,
                     "value": f.object_value,
                     "recorded_at": f.recorded_at}
                    for f in self.facts_as_of(subject, at=when,
                                              mode=m)]
        else:
            raise TemporalMemoryError(
                "snapshot scope must be entity|facts with a subject",
                context={"scope": scope})
        digest = content_hash({"scope": scope, "subject": subject,
                               "at": when, "mode": m.value,
                               "rows": rows})
        snap_id = f"snap-{digest[:32]}"
        snap = KnowledgeSnapshot(
            snapshot_id=snap_id, scope=scope, subject=subject,
            as_of=when, mode=m.value, digest=digest,
            rows=tuple(rows))
        stored, created = self._store.put_snapshot(snap)
        return stored, created

    def get_snapshot(self, snapshot_id: str) -> KnowledgeSnapshot:
        snap = self._store.get_snapshot(snapshot_id)
        if snap is None:
            raise TemporalMemoryError(
                f"snapshot not found: {snapshot_id}")
        return snap

    def fact_as_of(self, fact_id: str, at: str, *,
                   allow_future: bool = False) -> dict[str, Any]:
        """Reconstruct the belief state of one fact at ``at``.

        No look-ahead: a fact recorded after ``at`` is only returned
        when ``allow_future=True`` (explicit best-available mode).
        """
        when = self._normalize_at(at)
        fact = self._store.get_fact(fact_id)
        if fact is None:
            raise TemporalMemoryError(
                f"fact not found: {fact_id}",
                context={"fact_id": fact_id})
        revs = sorted(self._store.list_revisions("fact", fact_id),
                      key=lambda r: (r.version, r.changed_at))
        # existence: earliest recorded time across the whole chain
        # (the current row only carries the LATEST version's time)
        earliest = fact.recorded_at
        for r in revs:
            snap_rec = str(r.snapshot.get("recorded_at") or "")
            if snap_rec and snap_rec < earliest:
                earliest = snap_rec
        if earliest > when and not allow_future:
            raise TemporalMemoryError(
                "fact did not exist at the requested instant "
                "(no look-ahead)",
                context={"fact_id": fact_id, "earliest_recorded":
                         earliest, "at": when})
        # state at `when` = snapshot of the FIRST revision that
        # happened after `when` (i.e. state before that change);
        # if every revision is older, the current state stands.
        for r in revs:
            if r.changed_at > when:
                out = dict(r.snapshot)
                out["reconstructed_at"] = when
                out["reconstruction"] = (
                    "snapshot before first later revision")
                return out
        out = fact.as_dict()
        out["reconstructed_at"] = when
        out["reconstruction"] = "current state (no later revisions)"
        return out

    def changes_between(self, subject: str, t1: str, t2: str, *,
                        mode: TemporalMode | str =
                        TemporalMode.SYSTEM_TIME) -> dict[str, Any]:
        """What changed between two historical instants?"""
        if self._normalize_at(t1) > self._normalize_at(t2):
            raise TemporalMemoryError(
                "t1 must not be after t2",
                context={"t1": t1, "t2": t2})
        a = self.snapshot("entity", subject, t1, mode=mode)
        b = self.snapshot("entity", subject, t2, mode=mode)
        ids_a = {str(r.get("id")) for r in a[0].rows}
        ids_b = {str(r.get("id")) for r in b[0].rows}
        return {
            "subject": subject, "t1": t1, "t2": t2,
            "mode": (mode.value if isinstance(mode, TemporalMode)
                     else TemporalMode.coerce(str(mode)).value),
            "added": sorted(ids_b - ids_a),
            "removed": sorted(ids_a - ids_b),
            "surviving": sorted(ids_a & ids_b),
            "digest_t1": a[0].digest, "digest_t2": b[0].digest,
            "changed": a[0].digest != b[0].digest,
        }

    def revisions_of(self, object_type: str, object_id: str
                     ) -> list[dict[str, Any]]:
        return [r.as_dict() for r in self._store.list_revisions(
            object_type, object_id)]

    def historical_analyses(self, subject_id: str, at: str
                            ) -> list[dict[str, Any]]:
        """Conclusions previously reached (never promoted to facts)."""
        return [a.as_dict() for a in
                self.analyses_as_of(subject_id, at=at)]

    def publish_later(self, subject_id: str, *, than: str
                      ) -> dict[str, Any]:
        """Which information about the subject was recorded later?"""
        when = self._normalize_at(than)
        later_facts = [
            f.as_dict() for f in self._store.list_facts(
                subject_id=subject_id, status=None, limit=500)
            if f.recorded_at > when]
        return {
            "subject_id": subject_id, "known_before": when,
            "recorded_later": later_facts,
            "count": len(later_facts),
            "note": "excluded from any as-of view before "
                    f"{when} (no look-ahead)",
        }

    def stats(self) -> dict[str, Any]:
        counts = self._store.counts()
        return {
            "snapshots": counts.get("memory_snapshots", 0),
            "revisions": counts.get("memory_revisions", 0),
            "checked_at": utcnow_iso(),
        }
