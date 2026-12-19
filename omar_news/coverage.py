"""Coverage reports — observed counts and gaps only; expected
completeness is never invented."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from omar_data.types import FilterSpec

from .store import NewsStore


class CoverageService:
    def __init__(self, store: NewsStore, *,
                 now_fn: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    def report(self, *, start: str = "", end: str = "",
               source_id: str = "") -> dict[str, Any]:
        filters = [FilterSpec("archived", value=0)]
        if start:
            filters.append(FilterSpec("fetched_at", op="gte",
                                      value=start))
        if end:
            filters.append(FilterSpec("fetched_at", op="lte",
                                      value=end))
        if source_id:
            filters.append(FilterSpec("source_id", value=source_id))

        items = self._store.list_items(filters=tuple(filters),
                                       limit=self._store.MAX_PAGE)
        by_source: dict[str, int] = {}
        by_category: dict[str, int] = {}
        by_class: dict[str, int] = {}
        sentiment_covered = 0
        for it in items:
            by_source[str(it.get("source_id"))] = \
                by_source.get(str(it.get("source_id")), 0) + 1
            cat = str(it.get("event_category") or "other")
            by_category[cat] = by_category.get(cat, 0) + 1
            ev = str(it.get("event_class") or "unverified")
            by_class[ev] = by_class.get(ev, 0) + 1
            if it.get("sentiment_score") is not None:
                sentiment_covered += 1

        registered = self._store.list_sources()
        registered_ids = {s["source_id"] for s in registered}
        observed_ids = set(by_source)
        silent = sorted(registered_ids - observed_ids)
        unregistered = sorted(observed_ids - registered_ids)

        total = len(items)
        return {
            "window": {"start": start, "end": end},
            "items": total,
            "by_source": dict(sorted(by_source.items())),
            "by_category": dict(sorted(by_category.items())),
            "by_event_class": dict(sorted(by_class.items())),
            "sentiment_coverage": (
                round(sentiment_covered / total, 4) if total
                else None),
            "sources_registered": sorted(registered_ids),
            "sources_silent_in_window": silent,
            "sources_unregistered_observed": unregistered,
            "notes": [
                "counts are observed facts for the window — no "
                "expected-volume baseline is claimed",
                "sentiment coverage < 1.0 means abstentions, not "
                "neutral scoring",
            ],
            "generated_at": self._now().isoformat(timespec="seconds"),
        }

    def instrument_coverage(self, instrument_id: str, *,
                            limit: int = 50) -> dict[str, Any]:
        """Items linked to one instrument (via entities or provider
        hints) — observed only."""
        from omar_data.types import FilterSpec as FS
        rows = self._store.repo("news_entities").list(
            filters=(FS("instrument_id", value=instrument_id),),
            sorts=(), limit=200)
        item_ids = sorted({r["item_id"] for r in rows})
        items = []
        for iid in item_ids[:limit]:
            row = self._store.get_item(iid)
            if row:
                items.append({"item_id": iid,
                              "headline": row["headline"],
                              "published_at": row.get("published_at", ""),
                              "event_class": row.get("event_class", "")})
        return {"instrument_id": instrument_id,
                "mention_count": len(item_ids),
                "items": items,
                "note": "mentions come from entity extraction — "
                        "absence means not extracted, not "
                        "'no news'"}
