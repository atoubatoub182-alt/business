"""Clustering + timeline — items about the same story grouped by
shared entities and title similarity within a rolling window."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from .normalize import jaccard, title_tokens
from .store import NewsStore
from .types import Cluster, EventClass, NewsItem


class ClusterService:
    def __init__(self, store: NewsStore, *,
                 window_days: int = 7,
                 similarity_threshold: float = 0.55,
                 now_fn: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._window_days = window_days
        self._threshold = similarity_threshold
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    # -- assignment -------------------------------------------------------
    def assign(self, item: NewsItem, *,
               instrument_ids: Sequence[str] = (),
               category: str = "", event_class: str = ""
               ) -> str:
        """Join an existing cluster when story-similar, else create
        one. Returns cluster_id."""
        now = self._now().isoformat(timespec="seconds")
        cand_tokens = title_tokens(item.headline)
        window_start = (
            self._now() - timedelta(days=self._window_days)
        ).isoformat(timespec="seconds")
        active = self._store.list_clusters(filters=(), limit=200)
        best: tuple[float, dict] | None = None
        for cl in active:
            if cl.get("status") != "active":
                continue
            if (cl.get("last_seen") or "") < window_start:
                continue
            # shared instrument → strong signal
            shared_inst = False
            cl_inst = self._store.loads(cl.get("instrument_ids_json"),
                                        []) or []
            if instrument_ids and set(cl_inst) & set(instrument_ids):
                shared_inst = True
            # title similarity vs cluster headline
            cl_tokens = title_tokens(cl.get("headline") or "")
            sim = jaccard(cand_tokens, cl_tokens)
            if shared_inst:
                sim = max(sim, 0.6)
            if sim >= self._threshold and (best is None
                                           or sim > best[0]):
                best = (sim, cl)
        if best is not None:
            cl = best[1]
            self._store.add_member({
                "member_id": f"cm-{item.item_id}",
                "cluster_id": cl["cluster_id"],
                "item_id": item.item_id,
                "joined_at": now,
            })
            self._refresh(cl["cluster_id"], item, now,
                          category=category, event_class=event_class)
            return str(cl["cluster_id"])
        return self._create(item, now, instrument_ids=instrument_ids,
                            category=category,
                            event_class=event_class)

    def _create(self, item: NewsItem, now: str, *,
                instrument_ids: Sequence[str],
                category: str, event_class: str) -> str:
        seed = f"{item.item_id}|{item.headline}"
        cluster_id = "nc-" + hashlib.sha256(
            seed.encode()).hexdigest()[:24]
        self._store.insert_cluster({
            "cluster_id": cluster_id,
            "headline": item.headline[:300],
            "event_class": event_class or EventClass.UNVERIFIED.value,
            "event_category": category,
            "item_count": 1,
            "first_seen": now, "last_seen": now,
            "instrument_ids_json": self._store.dumps(
                sorted(set(instrument_ids))),
            "sources_json": self._store.dumps([item.source_id]),
            "status": "active",
            "created_at": now, "updated_at": now,
        })
        self._store.add_member({
            "member_id": f"cm-{item.item_id}",
            "cluster_id": cluster_id,
            "item_id": item.item_id,
            "joined_at": now,
        })
        return cluster_id

    def _refresh(self, cluster_id: str, item: NewsItem, now: str, *,
                 category: str, event_class: str) -> None:
        cl = self._store.get_cluster(cluster_id)
        if cl is None:
            return
        inst = set(self._store.loads(cl.get("instrument_ids_json"),
                                     []) or [])
        inst.update(item.related_instruments)
        sources = set(self._store.loads(cl.get("sources_json"),
                                        []) or [])
        sources.add(item.source_id)
        members = self._store.members_of(cluster_id)
        # strongest event class wins: confirmed > rumor > unverified
        rank = {EventClass.CONFIRMED.value: 3,
                EventClass.RUMOR.value: 2,
                EventClass.SPECULATIVE.value: 1,
                EventClass.UNVERIFIED.value: 0}
        new_class = event_class or cl.get("event_class") or ""
        old_class = cl.get("event_class") or ""
        if rank.get(new_class, 0) > rank.get(old_class, 0):
            chosen = new_class
        else:
            chosen = old_class or new_class
        self._store.update_cluster(cluster_id, {
            "item_count": len(members),
            "last_seen": max(now, cl.get("last_seen") or now),
            "instrument_ids_json": self._store.dumps(sorted(inst)),
            "sources_json": self._store.dumps(sorted(sources)),
            "event_class": chosen,
            "event_category": category or cl.get("event_category")
            or "",
            "updated_at": now,
        })

    # -- queries ----------------------------------------------------------
    def get(self, cluster_id: str) -> Cluster | None:
        row = self._store.get_cluster(cluster_id)
        if row is None:
            return None
        return Cluster(
            cluster_id=row["cluster_id"],
            headline=row["headline"],
            event_class=row.get("event_class", ""),
            event_category=row.get("event_category", ""),
            item_count=int(row.get("item_count") or 0),
            first_seen=row.get("first_seen", ""),
            last_seen=row.get("last_seen", ""),
            instrument_ids=tuple(self._store.loads(
                row.get("instrument_ids_json"), []) or []),
            sources=tuple(self._store.loads(
                row.get("sources_json"), []) or []),
            status=row.get("status", "active"))

    def list_clusters(self, *, status: str = "active",
                      limit: int = 100) -> list[Cluster]:
        from omar_data.types import FilterSpec
        rows = self._store.list_clusters(
            filters=(FilterSpec("status", value=status),)
            if status else (), limit=limit)
        out = []
        for row in rows:
            c = self.get(str(row["cluster_id"]))
            if c:
                out.append(c)
        return out

    def timeline(self, cluster_id: str) -> dict[str, Any]:
        """Ordered story timeline: members by join time with their
        headlines and classes — first report vs updates explicit."""
        members = self._store.members_of(cluster_id)
        entries: list[dict[str, Any]] = []
        for m in sorted(members, key=lambda r: r.get("joined_at", "")):
            item = self._store.get_item(str(m["item_id"]))
            if item is None:
                continue
            entries.append({
                "item_id": item["item_id"],
                "headline": item["headline"],
                "source_id": item["source_id"],
                "published_at": item.get("published_at", ""),
                "joined_at": m.get("joined_at", ""),
                "event_class": item.get("event_class", ""),
            })
        cl = self.get(cluster_id)
        return {
            "cluster_id": cluster_id,
            "headline": cl.headline if cl else "",
            "event_class": cl.event_class if cl else "",
            "first_seen": cl.first_seen if cl else "",
            "last_seen": cl.last_seen if cl else "",
            "entries": entries,
            "note": ("entries are ordered by ingestion; published_at "
                     "may differ — both are shown, neither is "
                     "rewritten"),
        }

    def archive_cluster(self, cluster_id: str, now: str) -> None:
        self._store.update_cluster(cluster_id, {
            "status": "archived", "updated_at": now})
