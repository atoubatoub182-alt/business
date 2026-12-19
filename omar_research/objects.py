"""Research objects — notes and theses with evidence links."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Sequence

from omar_data.types import FilterSpec

from .store import ResearchStore

_KINDS = {"note", "thesis"}
_STATUSES = {"draft", "active", "superseded", "retracted"}


class ResearchObjectService:
    def __init__(self, store: ResearchStore, *,
                 now_fn: Any = None) -> None:
        self._store = store
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    # -- create -----------------------------------------------------------
    def create_note(self, subject_id: str, title: str, body: str, *,
                    tags: Sequence[str] = (),
                    evidence_refs: Sequence[str] = ()
                    ) -> dict[str, Any]:
        if not subject_id or not title:
            raise ValueError("subject_id and title are required")
        return self._create(kind="note", subject_id=subject_id,
                            title=title, body=body, tags=tags,
                            evidence_refs=evidence_refs)

    def create_thesis(self, subject_id: str, statement: str, *,
                      rationale: str = "",
                      evidence_refs: Sequence[str] = (),
                      tags: Sequence[str] = ()
                      ) -> dict[str, Any]:
        if not subject_id or not statement:
            raise ValueError("subject_id and statement are required")
        return self._create(kind="thesis", subject_id=subject_id,
                            title=statement[:200],
                            body=rationale, tags=tags,
                            evidence_refs=evidence_refs)

    def _create(self, *, kind: str, subject_id: str, title: str,
                body: str, tags: Sequence[str],
                evidence_refs: Sequence[str]) -> dict[str, Any]:
        if kind not in _KINDS:
            raise ValueError(f"kind must be one of {sorted(_KINDS)}")
        now = self._now().isoformat(timespec="seconds")
        oid = "ro-" + hashlib.sha256(
            f"{kind}|{subject_id}|{title}|{now}".encode()
        ).hexdigest()[:32]
        row = {
            "object_id": oid, "kind": kind,
            "subject_id": subject_id, "title": title[:500],
            "body": body[:20000], "status": "draft",
            "tags_json": self._store.dumps(sorted(set(tags))),
            "evidence_refs_json": self._store.dumps(
                sorted(set(evidence_refs))),
            "created_at": now, "updated_at": now,
        }
        return self._public(self._store.insert_object(row))

    # -- update -----------------------------------------------------------
    def update(self, object_id: str, *,
               title: str | None = None, body: str | None = None,
               status: str | None = None,
               tags: Sequence[str] | None = None
               ) -> dict[str, Any]:
        row = self._store.get_object(object_id)
        if row is None:
            raise KeyError(f"unknown research object {object_id}")
        changes: dict[str, Any] = {}
        if title is not None:
            changes["title"] = title[:500]
        if body is not None:
            changes["body"] = body[:20000]
        if status is not None:
            if status not in _STATUSES:
                raise ValueError(
                    f"status must be one of {sorted(_STATUSES)}")
            changes["status"] = status
        if tags is not None:
            changes["tags_json"] = self._store.dumps(
                sorted(set(tags)))
        if not changes:
            return self._public(row)
        changes["updated_at"] = self._now().isoformat(
            timespec="seconds")
        return self._public(self._store.update_object(object_id,
                                                      changes))

    def link_evidence(self, object_id: str,
                      claim_ids: Sequence[str]) -> dict[str, Any]:
        row = self._store.get_object(object_id)
        if row is None:
            raise KeyError(f"unknown research object {object_id}")
        refs = set(self._store.loads(row.get("evidence_refs_json"),
                                     []) or [])
        refs.update(claim_ids)
        now = self._now().isoformat(timespec="seconds")
        return self._public(self._store.update_object(object_id, {
            "evidence_refs_json": self._store.dumps(sorted(refs)),
            "updated_at": now,
        }))

    # -- query --------------------------------------------------------------
    def get(self, object_id: str) -> dict[str, Any] | None:
        row = self._store.get_object(object_id)
        return self._public(row) if row else None

    def list(self, *, subject_id: str = "", kind: str = "",
             limit: int = 100) -> list[dict[str, Any]]:
        filters = []
        if subject_id:
            filters.append(FilterSpec("subject_id",
                                      value=subject_id))
        if kind:
            if kind not in _KINDS:
                raise ValueError(f"kind must be one of {sorted(_KINDS)}")
            filters.append(FilterSpec("kind", value=kind))
        rows = self._store.list_objects(filters=tuple(filters),
                                        limit=limit)
        return [self._public(r) for r in rows]

    @staticmethod
    def _public(row: dict) -> dict[str, Any]:
        return {
            "object_id": row["object_id"], "kind": row["kind"],
            "subject_id": row["subject_id"], "title": row["title"],
            "body": row.get("body", ""), "status": row.get(
                "status", "draft"),
            "tags": ResearchStore.loads(row.get("tags_json"), [])
            or [],
            "evidence_refs": ResearchStore.loads(
                row.get("evidence_refs_json"), []) or [],
            "created_at": row.get("created_at", ""),
            "updated_at": row.get("updated_at", ""),
        }
