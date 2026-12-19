"""Source registration + health — observed facts only (no fake
uptime claims)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .store import NewsStore
from .types import NewsSource

_RELIABILITY = {"official-feed", "aggregator", "unrated"}


class SourceService:
    def __init__(self, store: NewsStore,
                 now_fn: Any = None) -> None:
        self._store = store
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    def register(self, source_id: str, name: str, *,
                 provider_id: str = "", reliability: str = "unrated"
                 ) -> NewsSource:
        if not source_id or not name:
            raise ValueError("source_id and name are required")
        if reliability not in _RELIABILITY:
            raise ValueError(
                f"reliability must be one of {sorted(_RELIABILITY)}")
        now = self._now().isoformat(timespec="seconds")
        row = self._store.upsert_source({
            "source_id": source_id, "name": name,
            "provider_id": provider_id, "reliability": reliability,
            "status": "active", "added_at": now,
            "last_ingest_at": "", "item_count": 0,
            "created_at": now, "updated_at": now,
        })
        return self._to(row)

    def mark_ingest(self, source_id: str, count: int) -> None:
        row = self._store.get_source(source_id)
        if row is None:
            return
        now = self._now().isoformat(timespec="seconds")
        self._store.upsert_source({
            **row,
            "last_ingest_at": now,
            "item_count": int(row.get("item_count") or 0) + count,
            "updated_at": now,
        })

    def get(self, source_id: str) -> NewsSource | None:
        row = self._store.get_source(source_id)
        return self._to(row) if row else None

    def list(self) -> list[NewsSource]:
        return [self._to(r) for r in self._store.list_sources()]

    def health(self, source_id: str) -> dict[str, Any]:
        """Observed health: last ingest age + counts. 'unknown' when
        never ingested — never a fabricated uptime percentage."""
        row = self._store.get_source(source_id)
        if row is None:
            return {"source_id": source_id, "status": "unknown",
                    "reason": "not registered"}
        last = row.get("last_ingest_at") or ""
        if not last:
            return {"source_id": source_id, "status": "unknown",
                    "reason": "never ingested",
                    "item_count": int(row.get("item_count") or 0)}
        try:
            age = (self._now()
                   - datetime.fromisoformat(last)).total_seconds()
        except ValueError:
            age = float("inf")
        status = ("healthy" if age <= 86400 else
                  "stale" if age <= 7 * 86400 else "cold")
        return {"source_id": source_id, "status": status,
                "last_ingest_at": last,
                "age_seconds": round(age, 1),
                "item_count": int(row.get("item_count") or 0),
                "reliability": row.get("reliability", "unrated")}

    @staticmethod
    def _to(row: dict) -> NewsSource:
        return NewsSource(
            source_id=row["source_id"], name=row["name"],
            provider_id=row.get("provider_id", ""),
            reliability=row.get("reliability", "unrated"),
            added_at=row.get("added_at", ""),
            last_ingest_at=row.get("last_ingest_at", ""),
            item_count=int(row.get("item_count") or 0),
            status=row.get("status", "active"))
