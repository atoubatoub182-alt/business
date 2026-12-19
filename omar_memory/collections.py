"""Knowledge collections — workspaces that *reference* canonical
objects (never a separate source of truth)."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from .errors import CollectionNotFoundError, CollectionError
from .models import KnowledgeCollection, utcnow_iso
from .store import MemoryStore, MAX_PAGE
from .types import RetrievalScope

VALID_OBJECT_TYPES = frozenset({
    "entity", "fact", "relationship", "event", "analysis",
    "observation", "evidence", "claim",
})


class CollectionService:
    """Organise related knowledge without duplicating it."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda t, p: None)

    def create(self, name: str, *, description: str = "",
               tags: Sequence[str] = (),
               access_policy: Mapping[str, Any] | None = None
               ) -> tuple[KnowledgeCollection, bool]:
        if access_policy is not None:
            scope = str(access_policy.get("scope", "shared"))
            if scope not in (RetrievalScope.SHARED.value,
                             RetrievalScope.TASK.value):
                raise CollectionError(
                    f"invalid access scope: {scope!r}")
        col = KnowledgeCollection.create(
            name, description=description, tags=tuple(tags),
            access_policy=access_policy)
        stored, created = self._store.put_collection(col)
        if created:
            self._emit("memory.entity_created", {
                "schema": "memory.v1", "object_type": "collection",
                "collection_id": stored.collection_id,
                "name": stored.name,
            })
        return stored, created

    def get(self, collection_id: str) -> KnowledgeCollection:
        col = self._store.get_collection(collection_id)
        if col is None:
            raise CollectionNotFoundError(
                f"collection not found: {collection_id}")
        return col

    def add(self, collection_id: str, object_type: str,
            object_id: str, *, added_by: str = "system",
            workspace: str | None = None) -> bool:
        """Reference an existing object (validated) in a collection."""
        col = self.get(collection_id)
        if workspace:
            scope = str(col.access_policy.get("scope", "shared"))
            if scope == RetrievalScope.TASK.value and \
                    col.access_policy.get("workspace") != workspace:
                raise PermissionError(
                    "collection belongs to another workspace")
        if object_type not in VALID_OBJECT_TYPES:
            raise CollectionError(
                f"invalid object_type: {object_type!r}",
                context={"allowed": sorted(VALID_OBJECT_TYPES)})
        self._require_object(object_type, object_id)
        created = self._store.add_member(
            collection_id, object_type, object_id, added_by=added_by)
        if created:
            self._store.put_collection(col.with_updates() if hasattr(
                col, "with_updates") else _bump(col))
        return created

    def items(self, collection_id: str, *,
              object_type: str | None = None,
              limit: int = 100) -> list[dict[str, Any]]:
        self.get(collection_id)
        return self._store.list_members(
            collection_id, object_type=object_type,
            limit=min(int(limit), MAX_PAGE))

    def count(self, collection_id: str) -> int:
        return len(self.items(collection_id, limit=MAX_PAGE))

    def list(self, *, limit: int = 50) -> list[KnowledgeCollection]:
        # bounded scan over collection rows
        from omar_data.types import FilterSpec
        rows = self._store._repo("memory_collections").list(
            limit=min(int(limit), MAX_PAGE))
        out = []
        for r in rows:
            col = self._store.get_collection(r["collection_id"])
            if col:
                out.append(col)
        return out

    def _require_object(self, object_type: str, object_id: str) -> None:
        probe = {
            "entity": self._store.get_entity,
            "fact": self._store.get_fact,
            "event": self._store.get_event,
            "analysis": self._store.get_analysis,
            "observation": self._store.get_observation,
            "relationship": self._store.get_relationship,
        }.get(object_type)
        if probe is None:
            # evidence/claim ids are validated by omar_evidence when
            # that module is present — accepted as opaque refs here
            if object_type in ("evidence", "claim"):
                return
            raise CollectionError(f"no validator for {object_type}")
        if probe(object_id) is None:
            raise CollectionError(
                f"{object_type} not found: {object_id}",
                context={"object_type": object_type,
                         "object_id": object_id})


def _bump(col: KnowledgeCollection) -> KnowledgeCollection:
    import dataclasses
    return dataclasses.replace(col, version=col.version + 1,
                               updated_at=utcnow_iso())
