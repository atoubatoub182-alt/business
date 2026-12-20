"""Market persistence — 6 tables over ``omar_data`` (namespace
``market``). Raw provider payloads are preserved alongside
normalized bars; conflicts are rows, never silent overwrites."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from omar_data.module import RepositoryFactory
from omar_data.types import ColumnDef, FilterSpec, IndexDef, SortSpec, TableSchema

MAX_PAGE = 500


def _t(name: str, *cols: ColumnDef,
       indexes: Sequence[IndexDef] = (),
       versioned: bool = False) -> TableSchema:
    return TableSchema(
        name=name,
        columns=(ColumnDef("namespace", "TEXT", nullable=False), *cols),
        indexes=tuple(indexes),
        version_column="version" if versioned else None,
    )


SCHEMAS: tuple[TableSchema, ...] = (
    _t("market_bars",
       ColumnDef("bar_id", "TEXT", primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("interval", "TEXT", nullable=False),
       ColumnDef("ts", "TEXT", nullable=False),
       ColumnDef("ts_epoch", "INTEGER", nullable=False, default=0),
       ColumnDef("open", "REAL", nullable=False),
       ColumnDef("high", "REAL", nullable=False),
       ColumnDef("low", "REAL", nullable=False),
       ColumnDef("close", "REAL", nullable=False),
       ColumnDef("volume", "REAL", nullable=False, default=0),
       ColumnDef("currency", "TEXT", default=""),
       ColumnDef("provider_id", "TEXT", default=""),
       ColumnDef("source_ref", "TEXT", default=""),
       ColumnDef("fetched_at", "TEXT", default=""),
       ColumnDef("flags_json", "TEXT", nullable=False, default="[]"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(
           IndexDef(("instrument_id", "interval", "ts")),
           IndexDef(("instrument_id", "interval", "ts_epoch")),
           IndexDef(("provider_id",)),
       ),
       versioned=True),
    _t("market_raw_observations",
       ColumnDef("obs_id", "TEXT", primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("interval", "TEXT", default=""),
       ColumnDef("ts", "TEXT", default=""),
       ColumnDef("provider_id", "TEXT", default=""),
       ColumnDef("payload_json", "TEXT", nullable=False),
       ColumnDef("source_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("received_at", "TEXT", nullable=False),
       indexes=(IndexDef(("instrument_id", "interval", "ts")),
                IndexDef(("provider_id",)))),
    _t("market_conflicts",
       ColumnDef("conflict_id", "TEXT", primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("interval", "TEXT", nullable=False),
       ColumnDef("ts", "TEXT", nullable=False),
       ColumnDef("field", "TEXT", nullable=False),
       ColumnDef("existing_value", "TEXT", default=""),
       ColumnDef("incoming_value", "TEXT", default=""),
       ColumnDef("existing_provider", "TEXT", default=""),
       ColumnDef("incoming_provider", "TEXT", default=""),
       ColumnDef("detected_at", "TEXT", nullable=False),
       ColumnDef("resolution", "TEXT", default="open"),
       indexes=(IndexDef(("instrument_id", "interval", "resolution")),
                IndexDef(("ts",)))),
    _t("market_series_meta",
       ColumnDef("series_id", "TEXT", primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("interval", "TEXT", nullable=False),
       ColumnDef("first_ts", "TEXT", default=""),
       ColumnDef("last_ts", "TEXT", default=""),
       ColumnDef("bar_count", "INTEGER", nullable=False, default=0),
       ColumnDef("providers_json", "TEXT", nullable=False, default="[]"),
       ColumnDef("currency", "TEXT", default=""),
       ColumnDef("updated_at", "TEXT", nullable=False),
       indexes=(IndexDef(("instrument_id", "interval")),)),
    _t("market_corp_actions",
       ColumnDef("action_id", "TEXT", primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("action_type", "TEXT", nullable=False),
       ColumnDef("ex_date", "TEXT", nullable=False),
       ColumnDef("ratio", "REAL"),
       ColumnDef("amount", "REAL"),
       ColumnDef("currency", "TEXT", default=""),
       ColumnDef("description", "TEXT", default=""),
       ColumnDef("provider_id", "TEXT", default=""),
       ColumnDef("source_ref", "TEXT", default=""),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("instrument_id", "ex_date")),
                IndexDef(("action_type",)))),
    _t("market_action_revisions",
       ColumnDef("revision_id", "TEXT", primary_key=True),
       ColumnDef("event_id", "TEXT", nullable=False),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("provider_id", "TEXT", nullable=False),
       ColumnDef("source_ref", "TEXT", nullable=False),
       ColumnDef("revision_number", "INTEGER", nullable=False),
       ColumnDef("action_type", "TEXT", nullable=False),
       ColumnDef("effective_at", "TEXT", nullable=False),
       ColumnDef("published_at", "TEXT", nullable=False),
       ColumnDef("available_at", "TEXT", nullable=False),
       ColumnDef("recorded_at", "TEXT", nullable=False),
       ColumnDef("ratio", "REAL"),
       ColumnDef("amount", "REAL"),
       ColumnDef("currency", "TEXT", default=""),
       indexes=(IndexDef(("namespace", "instrument_id", "provider_id", "event_id", "revision_number"), unique=True),
                IndexDef(("instrument_id", "recorded_at")))),
    _t("market_quality_reports",
       ColumnDef("report_id", "TEXT", primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("interval", "TEXT", nullable=False),
       ColumnDef("window_start", "TEXT", nullable=False),
       ColumnDef("window_end", "TEXT", nullable=False),
       ColumnDef("scores_json", "TEXT", nullable=False),
       ColumnDef("computed_at", "TEXT", nullable=False),
       indexes=(IndexDef(("instrument_id", "interval", "window_end")),)),
)


class MarketStore:
    MAX_PAGE = MAX_PAGE

    def __init__(self, repositories: RepositoryFactory,
                 *, namespace: str = "market") -> None:
        self._factory = repositories
        self._ns = namespace
        self._repos: dict[str, Any] = {}

    @property
    def namespace(self) -> str:
        return self._ns

    def repo(self, table: str) -> Any:
        if table in self._repos:
            return self._repos[table]
        schema = next((s for s in SCHEMAS if s.name == table), None)
        if schema is None:
            raise KeyError(f"unknown market table {table!r}")
        repo = self._factory.create(schema, namespace=self._ns)
        self._repos[table] = repo
        return repo

    def ensure_schemas(self) -> None:
        for s in SCHEMAS:
            self.repo(s.name)

    # -- bars -------------------------------------------------------------
    def get_bar(self, bar_id: str) -> dict[str, Any] | None:
        return self.repo("market_bars").get(bar_id)

    def insert_bar(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("market_bars").insert(dict(row))

    def update_bar(self, bar_id: str, changes: Mapping[str, Any],
                   *, expected_version: int | None = None
                   ) -> dict[str, Any]:
        return self.repo("market_bars").update(
            bar_id, dict(changes), expected_version=expected_version)

    def list_bars(self, *, filters: Sequence[FilterSpec] = (),
                  sorts: Sequence[SortSpec] = (),
                  limit: int | None = None, offset: int = 0
                  ) -> list[dict[str, Any]]:
        return self.repo("market_bars").list(
            filters=filters, sorts=sorts,
            limit=min(limit or MAX_PAGE, MAX_PAGE), offset=offset)

    def count_bars(self, *, filters: Sequence[FilterSpec] = ()) -> int:
        return self.repo("market_bars").count(filters)

    # -- raw / conflicts --------------------------------------------------
    def insert_raw(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("market_raw_observations").insert(dict(row))

    def list_raw(self, *, filters: Sequence[FilterSpec] = (),
                 limit: int | None = None) -> list[dict[str, Any]]:
        return self.repo("market_raw_observations").list(
            filters=filters, limit=min(limit or MAX_PAGE, MAX_PAGE))

    def insert_conflict(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("market_conflicts").insert(dict(row))

    def list_conflicts(self, *, filters: Sequence[FilterSpec] = (),
                       limit: int | None = None) -> list[dict[str, Any]]:
        return self.repo("market_conflicts").list(
            filters=filters, limit=min(limit or MAX_PAGE, MAX_PAGE))

    def resolve_conflict(self, conflict_id: str, resolution: str) -> None:
        self.repo("market_conflicts").update(
            conflict_id, {"resolution": resolution})

    # -- series meta ------------------------------------------------------
    def upsert_series(self, row: Mapping[str, Any]) -> dict[str, Any]:
        repo = self.repo("market_series_meta")
        sid = row["series_id"]
        existing = repo.get(sid)
        if existing is None:
            return repo.insert(dict(row))
        return repo.update(sid, dict(row))

    def get_series(self, series_id: str) -> dict[str, Any] | None:
        return self.repo("market_series_meta").get(series_id)

    # -- actions / quality ------------------------------------------------
    def insert_action(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("market_corp_actions").insert(dict(row))

    def list_actions(self, *, filters: Sequence[FilterSpec] = (),
                     limit: int | None = None) -> list[dict[str, Any]]:
        return self.repo("market_corp_actions").list(
            filters=filters, sorts=[SortSpec("ex_date")],
            limit=min(limit or MAX_PAGE, MAX_PAGE))

    def insert_action_revision(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("market_action_revisions").insert(dict(row))

    def get_action_revision(self, revision_id: str) -> dict[str, Any] | None:
        return self.repo("market_action_revisions").get(revision_id)

    def list_action_revisions(self, instrument_id: str, *, offset: int = 0) -> list[dict[str, Any]]:
        return self.repo("market_action_revisions").list(
            filters=[FilterSpec("instrument_id", value=instrument_id)],
            sorts=[SortSpec("revision_id")], limit=MAX_PAGE, offset=offset)

    def insert_quality(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("market_quality_reports").insert(dict(row))

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def loads(text: str | None, default: Any) -> Any:
        if not text:
            return default
        try:
            return json.loads(text)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def dumps(value: Any) -> str:
        return json.dumps(value, sort_keys=True, default=str)
