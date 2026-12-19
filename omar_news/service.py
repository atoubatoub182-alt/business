"""NewsService — ingest pipeline and queries.

Pipeline per record: normalize → exact dedup → near dedup →
sentiment (abstain-aware) → event taxonomy + confirmed/rumor →
entity extraction (finance-linked) → clustering → alerts → persist.
Raw payloads are preserved verbatim in ``raw_json``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from omar_data.types import FilterSpec

from .alerts import AlertService
from .clustering import ClusterService
from .coverage import CoverageService
from .dedup import DedupService
from .events import classify
from .extraction import EntityExtractor
from .normalize import normalize_item, title_tokens
from .sentiment import SentimentAnalyzer
from .sources import SourceService
from .store import NewsStore
from .types import (
    Entity,
    NewsIngestReport,
    NewsItem,
)


class NewsService:
    def __init__(self, store: NewsStore, *,
                 instruments: Any | None = None,
                 emit: Callable[[str, Mapping[str, Any]], None] | None
                 = None,
                 now_fn: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        self._emit = emit
        self.sources = SourceService(store, now_fn=self._now)
        self.dedup = DedupService()
        self.sentiment = SentimentAnalyzer()
        self.extractor = EntityExtractor(instruments=instruments)
        self.clusters = ClusterService(store, now_fn=self._now)
        self.alerts = AlertService(store, now_fn=self._now)
        self.coverage = CoverageService(store, now_fn=self._now)

    # ------------------------------------------------------------- ingest
    def ingest(self, records: Sequence[Mapping[str, Any]] | Any, *,
               source_id: str, provider_id: str = ""
               ) -> NewsIngestReport:
        """Ingest raw news records (sequence of dicts, or a
        ProviderResult with .records/.source)."""
        # -- unwrap provider result ----------------------------------
        if hasattr(records, "records") and hasattr(records, "source"):
            source = records.source
            provider_id = provider_id or getattr(source, "provider_id",
                                                 "")
            records = [r.payload if hasattr(r, "payload") else dict(r)
                       for r in records.records]
        # sources are registered explicitly (never implicitly) —
        # unregistered ingest is allowed and flagged by coverage
        # -- existing items for dedup (bounded) ----------------------
        existing = self._store.list_items(
            filters=(FilterSpec("archived", value=0),),
            limit=self._store.MAX_PAGE)
        url_map: dict[str, NewsItem] = {}
        title_list: list[tuple[NewsItem, set[str]]] = []
        for row in existing:
            it = self._row_to_item(row)
            if it.url_norm:
                url_map[it.url_norm] = it
            title_list.append((it, title_tokens(it.headline)))

        created = exact = near = rejected = 0
        clusters_touched = 0
        alerts_raised = 0
        now = self._now().isoformat(timespec="seconds")

        for raw in records:
            try:
                raw_dict = dict(raw)
                item = normalize_item(
                    raw_dict, source_id=source_id,
                    provider_id=provider_id, fetched_at=now)
                item.raw_json = NewsStore.dumps(raw_dict)
            except (ValueError, TypeError):
                rejected += 1
                continue
            # exact dedup (same canonical identity)
            if item.item_id in {it.item_id for it, _ in title_list} \
                    or self._store.get_item(item.item_id) is not None:
                exact += 1
                continue
            # -- enrich (pure functions of the text; safe pre-dedup)
            sent = self.sentiment.analyze(item.headline, item.excerpt)
            item.sentiment_score = sent["score"]
            item.sentiment_label = sent["label"]
            ev = classify(f"{item.headline} {item.excerpt}")
            item.event_category = ev["event_category"]
            item.event_class = ev["event_class"]
            item.event_confidence = ev["event_class_confidence"]
            entities = self.extractor.extract(item)
            # -- dedup -----------------------------------------------
            dup = self.dedup.check(item, existing_url_norm=url_map,
                                   existing_titles=title_list)
            if dup.exact is not None:
                exact += 1
                continue
            if dup.near is not None:
                near += 1
                # attach to the existing story instead of dropping
                target_id = dup.near.item_id
                member = self._store.member_by_item(target_id)
                cluster_id = str(member["cluster_id"]) if member else ""
                if cluster_id:
                    try:
                        self._store.add_member({
                            "member_id": f"cm-{item.item_id}",
                            "cluster_id": cluster_id,
                            "item_id": item.item_id,
                            "joined_at": now,
                        })
                    except Exception:         # noqa: BLE001 — dup
                        pass
                    self.clusters._refresh(   # noqa: SLF001
                        cluster_id, item, now,
                        category=item.event_category,
                        event_class=item.event_class)
                    item.cluster_id = cluster_id
                # still store the item (distinct source, same story)
            inst_ids = sorted({e.instrument_id for e in entities
                               if e.instrument_id})
            inst_ids = list(dict.fromkeys(
                [*inst_ids, *item.related_instruments]))
            if not item.cluster_id:
                item.cluster_id = self.clusters.assign(
                    item, instrument_ids=inst_ids,
                    category=item.event_category,
                    event_class=item.event_class)
            clusters_touched += 1
            # -- persist ---------------------------------------------
            self._store.insert_item(self._item_to_row(item))
            import hashlib as _hl
            for e in entities:
                self._store.insert_entity({
                    "entity_id": "ne-" + _hl.sha256(
                        f"{item.item_id}|{e.key()}".encode()
                    ).hexdigest()[:32],
                    "item_id": item.item_id,
                    "kind": e.kind.value, "text": e.text,
                    "norm_text": e.text.lower(),
                    "instrument_id": e.instrument_id,
                    "confidence": e.confidence,
                    "created_at": now,
                })
            raised = self.alerts.evaluate(
                item, instrument_ids=inst_ids,
                cluster_id=item.cluster_id)
            alerts_raised += len(raised)
            created += 1
            if self._emit:
                try:
                    self._emit("news.item.ingested", {
                        "item_id": item.item_id,
                        "source_id": source_id,
                        "cluster_id": item.cluster_id,
                        "event_class": item.event_class,
                        "event_category": item.event_category,
                    })
                except Exception:             # noqa: BLE001
                    pass

        if created:
            self.sources.mark_ingest(source_id, created)
        return NewsIngestReport(
            received=len(records), created=created,
            duplicates_exact=exact, duplicates_near=near,
            rejected=rejected, clusters_touched=clusters_touched,
            alerts_raised=alerts_raised)

    def ingest_provider_result(self, result: Any, *,
                               source_id: str) -> NewsIngestReport:
        return self.ingest(result, source_id=source_id)

    # ------------------------------------------------------------- search
    def search(self, query: str = "", *, source_id: str = "",
               event_class: str = "", event_category: str = "",
               instrument_id: str = "", include_archived: bool = False,
               limit: int = 50) -> list[dict[str, Any]]:
        filters = []
        if not include_archived:
            filters.append(FilterSpec("archived", value=0))
        if source_id:
            filters.append(FilterSpec("source_id", value=source_id))
        if event_class:
            filters.append(FilterSpec("event_class", value=event_class))
        if event_category:
            filters.append(FilterSpec("event_category",
                                      value=event_category))
        if query:
            filters.append(FilterSpec("headline", op="like",
                                      value=f"%{query}%"))
        rows = self._store.list_items(filters=tuple(filters),
                                      limit=min(limit, 200))
        if instrument_id:
            ent_rows = self._store.repo("news_entities").list(
                filters=(FilterSpec("instrument_id",
                                    value=instrument_id),),
                sorts=(), limit=500)
            allow = {r["item_id"] for r in ent_rows}
            rows = [r for r in rows if r["item_id"] in allow]
        return [self._public(r) for r in rows]

    def get(self, item_id: str) -> NewsItem | None:
        row = self._store.get_item(item_id)
        return self._row_to_item(row) if row else None

    def entities(self, item_id: str) -> list[Entity]:
        from .types import EntityKind
        return [Entity(kind=EntityKind(r["kind"]), text=r["text"],
                       instrument_id=r.get("instrument_id", ""),
                       confidence=float(r.get("confidence") or 1.0))
                for r in self._store.entities_for(item_id)]

    # ------------------------------------------------------------- archive
    def archive(self, *, before: str) -> dict[str, int]:
        """Archive items fetched before ``before`` (ISO): full copy
        to news_archive + flagged archived (kept, never destroyed)."""
        now = self._now().isoformat(timespec="seconds")
        rows = self._store.list_items(
            filters=(FilterSpec("archived", value=0),
                     FilterSpec("fetched_at", op="lt", value=before)),
            limit=self._store.MAX_PAGE)
        count = 0
        for row in rows:
            self._store.insert_archive({
                "item_id": row["item_id"],
                "archived_at": now,
                "item_json": self._store.dumps(dict(row)),
                "created_at": now,
            })
            self._store.update_item(str(row["item_id"]),
                                    {"archived": 1,
                                     "updated_at": now})
            count += 1
        return {"archived": count}

    def restore(self, item_id: str) -> bool:
        row = self._store.get_archive(item_id)
        if row is None:
            return False
        now = self._now().isoformat(timespec="seconds")
        self._store.update_item(item_id,
                                {"archived": 0, "updated_at": now})
        return True

    # ------------------------------------------------------------- helpers
    def timeline(self, cluster_id: str) -> dict[str, Any]:
        return self.clusters.timeline(cluster_id)

    @staticmethod
    def _item_to_row(item: NewsItem) -> dict[str, Any]:
        now = item.fetched_at
        return {
            "item_id": item.item_id, "headline": item.headline,
            "url_norm": item.url_norm, "url": item.url,
            "publisher": item.publisher, "source_id": item.source_id,
            "provider_id": item.provider_id,
            "published_at": item.published_at,
            "fetched_at": item.fetched_at,
            "excerpt": item.excerpt, "language": item.language,
            "topics_json": NewsStore.dumps(list(item.topics)),
            "related_json": NewsStore.dumps(
                list(item.related_instruments)),
            "sentiment_score": item.sentiment_score,
            "sentiment_label": item.sentiment_label,
            "event_category": item.event_category,
            "event_class": item.event_class,
            "event_confidence": item.event_confidence,
            "cluster_id": item.cluster_id,
            "archived": 0, "raw_json": item.raw_json,
            "created_at": now, "updated_at": now,
        }

    @staticmethod
    def _row_to_item(row: Mapping[str, Any]) -> NewsItem:
        return NewsItem(
            item_id=str(row["item_id"]),
            headline=str(row.get("headline") or ""),
            url=str(row.get("url") or ""),
            url_norm=str(row.get("url_norm") or ""),
            publisher=str(row.get("publisher") or ""),
            source_id=str(row.get("source_id") or ""),
            provider_id=str(row.get("provider_id") or ""),
            published_at=str(row.get("published_at") or ""),
            fetched_at=str(row.get("fetched_at") or ""),
            excerpt=str(row.get("excerpt") or ""),
            language=str(row.get("language") or ""),
            topics=tuple(NewsStore.loads(row.get("topics_json"), [])
                         or []),
            related_instruments=tuple(NewsStore.loads(
                row.get("related_json"), []) or []),
            sentiment_score=row.get("sentiment_score"),
            sentiment_label=str(row.get("sentiment_label") or ""),
            event_category=str(row.get("event_category") or ""),
            event_class=str(row.get("event_class") or "unverified"),
            event_confidence=float(row.get("event_confidence") or 0.0),
            cluster_id=str(row.get("cluster_id") or ""),
            archived=bool(row.get("archived")),
            raw_json=str(row.get("raw_json") or "{}"))

    @staticmethod
    def _public(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "item_id": row["item_id"],
            "headline": row["headline"],
            "url": row.get("url", ""),
            "source_id": row.get("source_id", ""),
            "publisher": row.get("publisher", ""),
            "published_at": row.get("published_at", ""),
            "sentiment_score": row.get("sentiment_score"),
            "sentiment_label": row.get("sentiment_label", ""),
            "event_category": row.get("event_category", ""),
            "event_class": row.get("event_class", ""),
            "event_confidence": row.get("event_confidence", 0.0),
            "cluster_id": row.get("cluster_id", ""),
            "archived": bool(row.get("archived")),
        }
