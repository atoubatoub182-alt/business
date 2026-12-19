"""Relationship repository — temporal, evidence-backed, validated."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from .errors import (
    RelationshipNotFoundError,
    RelationshipValidationError,
)
from .models import (
    KnowledgeEvidenceRef,
    KnowledgeRelationship,
    KnowledgeSourceRef,
    utcnow_iso,
)
from .store import MemoryStore, MAX_PAGE
from .types import SIGNIFICANT_RELATIONSHIPS, KnowledgeStatus


class RelationshipRepository:
    """Durable relationships between knowledge objects.

    Rules:

    * endpoints must exist as knowledge objects (entity / fact /
      event / analysis / observation) — invalid references rejected;
    * significant relationship types require evidence or source
      references (configurable via ``require_evidence``);
    * ``invalidate`` keeps the row with ``valid_to`` set — history is
      never destroyed;
    * self-edges rejected at the model layer.
    """

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        require_evidence: bool = True,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda t, p: None)
        self._require_evidence = require_evidence

    # ------------------------------------------------------------------
    def node_exists(self, object_id: str) -> bool:
        """Endpoint must be a known knowledge object (or an evidence /
        claim reference, which are validated by their own module)."""
        if self._store.get_entity(object_id) is not None:
            return True
        if self._store.get_fact(object_id) is not None:
            return True
        if self._store.get_event(object_id) is not None:
            return True
        if self._store.get_analysis(object_id) is not None:
            return True
        if self._store.get_observation(object_id) is not None:
            return True
        # memory-prefixed ids must have been checked above — if we
        # got here they do not exist (dangling rejected)
        if object_id.startswith(("ent-", "fact-", "evt-", "ana-",
                                 "obs-", "col-", "task-", "mrg-",
                                 "gedge-")):
            return False
        # external namespaces (evidence ids, acquire instruments,
        # plain source ids) are accepted as opaque references
        return ":" in object_id or object_id.startswith(
            ("ev-", "clm-", "src-"))

    def record(
        self,
        from_id: str,
        to_id: str,
        rel_type: str,
        *,
        valid_from: str | None = None,
        valid_to: str | None = None,
        evidence_refs: Sequence[Any] = (),
        source_refs: Sequence[Any] = (),
        properties: Mapping[str, Any] | None = None,
        validate_endpoints: bool = True,
    ) -> tuple[KnowledgeRelationship, bool]:
        """Create a relationship (idempotent by content identity)."""
        if validate_endpoints:
            for endpoint in (from_id, to_id):
                if not self.node_exists(endpoint):
                    raise RelationshipValidationError(
                        f"unknown relationship endpoint: {endpoint}",
                        context={"endpoint": endpoint})
        ev = tuple(_ev(e) for e in evidence_refs)
        src = tuple(_src(s) for s in source_refs)
        rel_type_norm = str(rel_type).strip().upper()
        if self._require_evidence \
                and rel_type_norm in SIGNIFICANT_RELATIONSHIPS \
                and not ev and not src:
            raise RelationshipValidationError(
                f"significant relationship {rel_type_norm} requires "
                "evidence or source references",
                context={"from_id": from_id, "to_id": to_id,
                         "rel_type": rel_type_norm})
        rel = KnowledgeRelationship.create(
            from_id, to_id, rel_type_norm, valid_from=valid_from,
            valid_to=valid_to, evidence_refs=ev, source_refs=src,
            properties=properties,
        )
        stored, created = self._store.put_relationship(rel)
        if created:
            self._emit("memory.relationship_created", {
                "schema": "memory.v1", "rel_id": stored.rel_id,
                "from_id": stored.from_id, "to_id": stored.to_id,
                "rel_type": stored.rel_type,
                "has_evidence": bool(stored.evidence_refs),
            })
        return stored, created

    def get(self, rel_id: str) -> KnowledgeRelationship:
        rel = self._store.get_relationship(rel_id)
        if rel is None:
            raise RelationshipNotFoundError(
                f"relationship not found: {rel_id}",
                context={"rel_id": rel_id})
        return rel

    def try_get(self, rel_id: str) -> KnowledgeRelationship | None:
        return self._store.get_relationship(rel_id)

    def query(
        self, *, from_id: str | None = None, to_id: str | None = None,
        rel_type: str | None = None,
        status: str | None = KnowledgeStatus.ACTIVE.value,
        active_at: str | None = None,
        limit: int = 100, offset: int = 0,
    ) -> list[KnowledgeRelationship]:
        rows = self._store.list_relationships(
            from_id=from_id, to_id=to_id, rel_type=rel_type,
            status=status, limit=min(int(limit), MAX_PAGE),
            offset=int(offset))
        if active_at is not None:
            rows = [r for r in rows if r.is_valid_at(active_at)]
        return rows

    def all_of(self, object_id: str, *, active_at: str | None = None,
               limit: int = 100) -> list[KnowledgeRelationship]:
        out: list[KnowledgeRelationship] = []
        for direction in ("from", "to"):
            rows = self._store.list_relationships(
                **({"from_id": object_id} if direction == "from"
                   else {"to_id": object_id}),
                limit=min(int(limit), MAX_PAGE))
            out.extend(rows)
        if active_at is not None:
            out = [r for r in out if r.is_valid_at(active_at)]
        out.sort(key=lambda r: (r.rel_type, r.rel_id))
        return out

    def invalidate(self, rel_id: str, *, reason: str,
                   at: str | None = None) -> KnowledgeRelationship:
        rel = self.get(rel_id)
        if rel.status is not KnowledgeStatus.ACTIVE:
            raise RelationshipValidationError(
                f"relationship not active: {rel.status.value}")
        if not reason or not str(reason).strip():
            raise RelationshipValidationError("invalidation reason required")
        # append-only history: snapshot previous state first
        from .models import ChangeKind, KnowledgeRevision
        self._store.add_revision(KnowledgeRevision.create(
            "relationship", rel_id, rel.version,
            ChangeKind.CORRECTED, rel.as_dict(),
            changed_fields=("status", "valid_to"),
            note=str(reason)[:200]))
        stored, _ = self._store.put_relationship(
            rel.invalidate(at=at, reason=str(reason)))
        self._emit("memory.relationship_invalidated", {
            "schema": "memory.v1", "rel_id": rel_id,
            "reason": str(reason)[:200],
        })
        return stored

    def revise_properties(self, rel_id: str,
                          properties: Mapping[str, Any], *,
                          actor: str = "system") -> KnowledgeRelationship:
        rel = self.get(rel_id)
        from .models import ChangeKind, KnowledgeRevision
        self._store.add_revision(KnowledgeRevision.create(
            "relationship", rel_id, rel.version, ChangeKind.NEW,
            rel.as_dict(), changed_fields=("properties",),
            actor=actor, note="properties revised",
        ))
        merged = dict(rel.properties)
        merged.update(dict(properties))
        import dataclasses
        stored, _ = self._store.put_relationship(dataclasses.replace(
            rel, properties=merged, version=rel.version + 1,
            updated_at=utcnow_iso()))
        return stored

    def count(self, **kwargs: Any) -> int:
        return len(self._store.list_relationships(
            limit=MAX_PAGE, **kwargs))


def _ev(e: Any) -> KnowledgeEvidenceRef:
    if isinstance(e, KnowledgeEvidenceRef):
        return e
    if isinstance(e, Mapping):
        return KnowledgeEvidenceRef(**dict(e))
    return KnowledgeEvidenceRef(evidence_id=str(e))


def _src(s: Any) -> KnowledgeSourceRef:
    if isinstance(s, KnowledgeSourceRef):
        return s
    if isinstance(s, Mapping):
        return KnowledgeSourceRef(**dict(s))
    return KnowledgeSourceRef(source_id=str(s))
