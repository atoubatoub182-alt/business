"""News persistence (namespace ``news``) — items, entities,
clusters, members, sources, alerts, archive.

Reuses omar_data repositories (no second database framework).
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from omar_data.types import ColumnDef, FilterSpec, IndexDef, TableSchema

__all__ = ["NewsStore", "SCHEMAS", "MAX_PAGE"]

MAX_PAGE = 500


def _t(name: str, *cols: ColumnDef,
       indexes: tuple[IndexDef, ...] = (),
       versioned: bool = False) -> TableSchema:
    return TableSchema(
        name=name,
        columns=(ColumnDef("namespace", "TEXT", nullable=False), *cols),
        indexes=tuple(indexes),
        version_column="version" if versioned else None,
    )


SCHEMAS: tuple[TableSchema, ...] = (
    _t("news_items",
       ColumnDef("item_id", "TEXT", primary_key=True),
       ColumnDef("headline", "TEXT", nullable=False),
       ColumnDef("url_norm", "TEXT", default=""),
       ColumnDef("url", "TEXT", default=""),
       ColumnDef("publisher", "TEXT", default=""),
       ColumnDef("source_id", "TEXT", nullable=False),
       ColumnDef("provider_id", "TEXT", default=""),
       ColumnDef("published_at", "TEXT", default=""),
       ColumnDef("fetched_at", "TEXT", nullable=False),
       ColumnDef("excerpt", "TEXT", default=""),
       ColumnDef("language", "TEXT", default=""),
       ColumnDef("topics_json", "TEXT", default="[]"),
       ColumnDef("related_json", "TEXT", default="[]"),
       ColumnDef("sentiment_score", "REAL"),
       ColumnDef("sentiment_label", "TEXT", default=""),
       ColumnDef("event_category", "TEXT", default=""),
       ColumnDef("event_class", "TEXT", default="unverified"),
       ColumnDef("event_confidence", "REAL", default=0.0),
       ColumnDef("cluster_id", "TEXT", default=""),
       ColumnDef("archived", "INTEGER", default=0),
       ColumnDef("raw_json", "TEXT", default="{}"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       indexes=(
           IndexDef(("source_id",)),
           IndexDef(("cluster_id",)),
           IndexDef(("published_at",)),
           IndexDef(("archived",)),
       )),
    _t("news_entities",
       ColumnDef("entity_id", "TEXT", primary_key=True),
       ColumnDef("item_id", "TEXT", nullable=False),
       ColumnDef("kind", "TEXT", nullable=False),
       ColumnDef("text", "TEXT", nullable=False),
       ColumnDef("norm_text", "TEXT", nullable=False),
       ColumnDef("instrument_id", "TEXT", default=""),
       ColumnDef("confidence", "REAL", default=1.0),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(
           IndexDef(("item_id",)),
           IndexDef(("norm_text",)),
           IndexDef(("instrument_id",)),
       )),
    _t("news_clusters",
       ColumnDef("cluster_id", "TEXT", primary_key=True),
       ColumnDef("headline", "TEXT", nullable=False),
       ColumnDef("event_class", "TEXT", default="unverified"),
       ColumnDef("event_category", "TEXT", default=""),
       ColumnDef("item_count", "INTEGER", default=0),
       ColumnDef("first_seen", "TEXT", nullable=False),
       ColumnDef("last_seen", "TEXT", nullable=False),
       ColumnDef("instrument_ids_json", "TEXT", default="[]"),
       ColumnDef("sources_json", "TEXT", default="[]"),
       ColumnDef("status", "TEXT", default="active"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       indexes=(IndexDef(("status",)),)),
    _t("news_cluster_members",
       ColumnDef("member_id", "TEXT", primary_key=True),
       ColumnDef("cluster_id", "TEXT", nullable=False),
       ColumnDef("item_id", "TEXT", nullable=False),
       ColumnDef("joined_at", "TEXT", nullable=False),
       indexes=(
           IndexDef(("cluster_id",)),
           IndexDef(("item_id",)),
       )),
    _t("news_sources",
       ColumnDef("source_id", "TEXT", primary_key=True),
       ColumnDef("name", "TEXT", nullable=False),
       ColumnDef("provider_id", "TEXT", default=""),
       ColumnDef("reliability", "TEXT", default="unrated"),
       ColumnDef("status", "TEXT", default="active"),
       ColumnDef("added_at", "TEXT", nullable=False),
       ColumnDef("last_ingest_at", "TEXT", default=""),
       ColumnDef("item_count", "INTEGER", default=0),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       indexes=(IndexDef(("status",)),)),
    _t("news_alerts",
       ColumnDef("alert_id", "TEXT", primary_key=True),
       ColumnDef("rule_id", "TEXT", nullable=False),
       ColumnDef("item_id", "TEXT", nullable=False),
       ColumnDef("cluster_id", "TEXT", default=""),
       ColumnDef("message", "TEXT", nullable=False),
       ColumnDef("severity", "TEXT", default="info"),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(
           IndexDef(("rule_id",)),
           IndexDef(("item_id",)),
       )),
    _t("news_archive",
       ColumnDef("item_id", "TEXT", primary_key=True),
       ColumnDef("archived_at", "TEXT", nullable=False),
       ColumnDef("item_json", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("archived_at",)),)),
)


class NewsStore:
    MAX_PAGE = MAX_PAGE

    def __init__(self, repositories: Any, *,
                 namespace: str = "news") -> None:
        self._factory = repositories
        self._ns = namespace
        self._repos: dict[str, Any] = {}

    def repo(self, table: str) -> Any:
        if table in self._repos:
            return self._repos[table]
        schema = next((s for s in SCHEMAS if s.name == table), None)
        if schema is None:
            raise KeyError(f"unknown news table {table!r}")
        repo = self._factory.create(schema, namespace=self._ns)
        self._repos[table] = repo
        return repo

    def ensure_schemas(self) -> None:
        for s in SCHEMAS:
            self.repo(s.name)

    @staticmethod
    def loads(text: str | None, default: Any = None) -> Any:
        if not text:
            return default
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def dumps(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False,
                          separators=(",", ":"))

    # -- items ------------------------------------------------------------
    def insert_item(self, row: Mapping[str, Any]) -> dict:
        return self.repo("news_items").insert(dict(row))

    def get_item(self, item_id: str) -> dict | None:
        return self.repo("news_items").get(item_id)

    def update_item(self, item_id: str,
                    changes: Mapping[str, Any]) -> dict:
        return self.repo("news_items").update(item_id, dict(changes))

    def list_items(self, *, filters: Sequence[FilterSpec] = (),
                   limit: int = 100, offset: int = 0
                   ) -> list[dict]:
        return self.repo("news_items").list(
            filters=filters, sorts=(),
            limit=min(limit or MAX_PAGE, MAX_PAGE), offset=offset)

    def count_items(self, *, filters: Sequence[FilterSpec] = ()) -> int:
        return self.repo("news_items").count(filters)

    def delete_item(self, item_id: str) -> None:
        self.repo("news_items").delete(item_id)

    # -- entities ---------------------------------------------------------
    def insert_entity(self, row: Mapping[str, Any]) -> dict:
        return self.repo("news_entities").insert(dict(row))

    def entities_for(self, item_id: str) -> list[dict]:
        return self.repo("news_entities").list(
            filters=(FilterSpec("item_id", value=item_id),),
            sorts=(), limit=MAX_PAGE)

    def entities_by_norm(self, norm_text: str) -> list[dict]:
        return self.repo("news_entities").list(
            filters=(FilterSpec("norm_text", value=norm_text),),
            sorts=(), limit=MAX_PAGE)

    # -- clusters ---------------------------------------------------------
    def insert_cluster(self, row: Mapping[str, Any]) -> dict:
        return self.repo("news_clusters").insert(dict(row))

    def get_cluster(self, cluster_id: str) -> dict | None:
        return self.repo("news_clusters").get(cluster_id)

    def update_cluster(self, cluster_id: str,
                       changes: Mapping[str, Any]) -> dict:
        return self.repo("news_clusters").update(
            cluster_id, dict(changes))

    def list_clusters(self, *, filters: Sequence[FilterSpec] = (),
                      limit: int = 100) -> list[dict]:
        return self.repo("news_clusters").list(
            filters=filters, sorts=(),
            limit=min(limit or MAX_PAGE, MAX_PAGE))

    def add_member(self, row: Mapping[str, Any]) -> dict:
        return self.repo("news_cluster_members").insert(dict(row))

    def members_of(self, cluster_id: str) -> list[dict]:
        return self.repo("news_cluster_members").list(
            filters=(FilterSpec("cluster_id", value=cluster_id),),
            sorts=(), limit=MAX_PAGE)

    def member_by_item(self, item_id: str) -> dict | None:
        rows = self.repo("news_cluster_members").list(
            filters=(FilterSpec("item_id", value=item_id),),
            sorts=(), limit=1)
        return rows[0] if rows else None

    # -- sources ----------------------------------------------------------
    def upsert_source(self, row: Mapping[str, Any]) -> dict:
        repo = self.repo("news_sources")
        existing = repo.get(row["source_id"])
        if existing is None:
            return repo.insert(dict(row))
        return repo.update(row["source_id"], dict(row))

    def get_source(self, source_id: str) -> dict | None:
        return self.repo("news_sources").get(source_id)

    def list_sources(self) -> list[dict]:
        return self.repo("news_sources").list(
            filters=(), sorts=(), limit=MAX_PAGE)

    # -- alerts -----------------------------------------------------------
    def insert_alert(self, row: Mapping[str, Any]) -> dict:
        return self.repo("news_alerts").insert(dict(row))

    def list_alerts(self, *, filters: Sequence[FilterSpec] = (),
                    limit: int = 100) -> list[dict]:
        return self.repo("news_alerts").list(
            filters=filters, sorts=(),
            limit=min(limit or MAX_PAGE, MAX_PAGE))

    # -- archive ----------------------------------------------------------
    def insert_archive(self, row: Mapping[str, Any]) -> dict:
        return self.repo("news_archive").insert(dict(row))

    def get_archive(self, item_id: str) -> dict | None:
        return self.repo("news_archive").get(item_id)
