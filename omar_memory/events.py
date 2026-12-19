"""Event memory — deduplicated, temporally ordered, revisable."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from .errors import EventNotFoundError, EventValidationError
from .models import (
    ChangeKind,
    KnowledgeEvent,
    KnowledgeEvidenceRef,
    KnowledgeRevision,
    KnowledgeSourceRef,
    utcnow_iso,
)
from .store import MemoryStore, MAX_PAGE
from .types import EventCategory, KnowledgeStatus


class EventRepository:
    """Historical event memory with deterministic deduplication.

    Dedup: an event's ``dedup_key`` (auto-derived from type + title +
  occurred_at + entities, or caller-supplied) identifies the same
    real-world occurrence — re-ingesting it returns the stored event
    with ``created=False`` instead of a duplicate row.
    """

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda t, p: None)

    def record(
        self,
        event_type: EventCategory | str,
        title: str,
        occurred_at: str,
        *,
        published_at: str | None = None,
        recorded_at: str | None = None,
        dedup_key: str | None = None,
        entity_ids: Sequence[str] = (),
        instrument_ids: Sequence[str] = (),
        evidence_refs: Sequence[Any] = (),
        source_refs: Sequence[Any] = (),
        payload: Mapping[str, Any] | None = None,
    ) -> tuple[KnowledgeEvent, bool]:
        try:
            event = KnowledgeEvent.create(
                event_type, title, occurred_at,
                published_at=published_at, recorded_at=recorded_at,
                dedup_key=dedup_key, entity_ids=tuple(entity_ids),
                instrument_ids=tuple(instrument_ids),
                evidence_refs=tuple(_ev(e) for e in evidence_refs),
                source_refs=tuple(_src(s) for s in source_refs),
                payload=payload,
            )
        except ValueError as exc:
            raise EventValidationError(str(exc)) from exc
        # dedup before insert: identical occurrence → existing row
        if event.dedup_key:
            existing = self._store.find_event_by_dedup(event.dedup_key)
            if existing is not None:
                return existing, False
        stored, created = self._store.put_event(event)
        if created:
            self._emit("memory.event_recorded", {
                "schema": "memory.v1", "event_id": stored.event_id,
                "event_type": stored.event_type.value,
                "occurred_at": stored.occurred_at,
                "entity_ids": list(stored.entity_ids),
            })
        return stored, created

    def get(self, event_id: str) -> KnowledgeEvent:
        ev = self._store.get_event(event_id)
        if ev is None:
            raise EventNotFoundError(
                f"event not found: {event_id}",
                context={"event_id": event_id})
        return ev

    def try_get(self, event_id: str) -> KnowledgeEvent | None:
        return self._store.get_event(event_id)

    def search(
        self, *, event_type: EventCategory | str | None = None,
        entity_id: str | None = None, since: str | None = None,
        until: str | None = None, limit: int = 50,
        offset: int = 0,
    ) -> list[KnowledgeEvent]:
        etype = (EventCategory.coerce(event_type).value
                 if event_type else None)
        return self._store.list_events(
            event_type=etype, entity_id=entity_id, since=since,
            until=until, limit=min(int(limit), MAX_PAGE),
            offset=int(offset))

    def revise(
        self,
        event_id: str,
        *,
        title: str | None = None,
        occurred_at: str | None = None,
        payload: Mapping[str, Any] | None = None,
        change_kind: ChangeKind | str = ChangeKind.SOURCE_CORRECTION,
        actor: str = "system",
        note: str | None = None,
    ) -> KnowledgeEvent:
        """Revise event information without destroying the original.

        The previous version is snapshotted into ``memory_revisions``.
        Re-ingesting the original dedup key afterwards still returns
        the stored (current) event — dedup never resurrects history.
        """
        ev = self.get(event_id)
        changes: dict[str, Any] = {}
        if title is not None:
            changes["title"] = str(title).strip()[:512]
        if occurred_at is not None:
            from .models import iso
            changes["occurred_at"] = iso(occurred_at,
                                         field_name="occurred_at")
        if payload is not None:
            merged = dict(ev.payload)
            merged.update(dict(payload))
            changes["payload"] = merged
        if not changes:
            return ev
        self._store.add_revision(KnowledgeRevision.create(
            "event", event_id, ev.version, change_kind, ev.as_dict(),
            changed_fields=tuple(sorted(changes)),
            actor=actor, note=note,
        ))
        revised = KnowledgeEvent(
            event_id=ev.event_id, event_type=ev.event_type,
            title=changes.get("title", ev.title),
            occurred_at=changes.get("occurred_at", ev.occurred_at),
            published_at=ev.published_at, recorded_at=utcnow_iso(),
            dedup_key=ev.dedup_key, entity_ids=ev.entity_ids,
            instrument_ids=ev.instrument_ids,
            evidence_refs=ev.evidence_refs, source_refs=ev.source_refs,
            status=ev.status, revision_of=ev.revision_of,
            payload=changes.get("payload", ev.payload),
            version=ev.version + 1,
        )
        stored, _ = self._store.put_event(revised)
        self.index_reindex(stored)
        self._emit("memory.event_recorded", {
            "schema": "memory.v1", "event_id": event_id,
            "action": "revised", "version": stored.version,
        })
        return stored

    def index_reindex(self, event: KnowledgeEvent) -> None:
        self._store.index_document("event", event.event_id, event.title,
                                   " ".join(event.entity_ids))

    def count(self) -> int:
        return self._store.counts().get("memory_events", 0)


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
