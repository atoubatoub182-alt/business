"""Intelligence persistence (namespace ``intelligence``) — agent
runs, syntheses, missions. Reuses omar_data repositories."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from omar_data.types import ColumnDef, FilterSpec, IndexDef, TableSchema

__all__ = ["IntelligenceStore", "SCHEMAS", "MAX_PAGE"]

MAX_PAGE = 500


def _t(name: str, *cols: ColumnDef,
       indexes: tuple[IndexDef, ...] = ()) -> TableSchema:
    return TableSchema(
        name=name,
        columns=(ColumnDef("namespace", "TEXT", nullable=False), *cols),
        indexes=tuple(indexes),
        version_column=None,
    )


SCHEMAS: tuple[TableSchema, ...] = (
    _t("intelligence_agent_runs",
       ColumnDef("run_id", "TEXT", primary_key=True),
       ColumnDef("agent_id", "TEXT", nullable=False),
       ColumnDef("subject_id", "TEXT", default=""),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("run_json", "TEXT", nullable=False),
       ColumnDef("cost_usd", "REAL", default=0.0),
       ColumnDef("provider_id", "TEXT", default=""),
       ColumnDef("started_at", "TEXT", nullable=False),
       ColumnDef("finished_at", "TEXT", default=""),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(
           IndexDef(("agent_id",)),
           IndexDef(("subject_id",)),
       )),
    _t("intelligence_syntheses",
       ColumnDef("synthesis_id", "TEXT", primary_key=True),
       ColumnDef("subject_id", "TEXT", nullable=False),
       ColumnDef("synthesis_json", "TEXT", nullable=False),
       ColumnDef("generated_at", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("subject_id",)),)),
    _t("intelligence_missions",
       ColumnDef("mission_id", "TEXT", primary_key=True),
       ColumnDef("subject_id", "TEXT", nullable=False),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("mission_json", "TEXT", nullable=False),
       ColumnDef("started_at", "TEXT", nullable=False),
       ColumnDef("finished_at", "TEXT", default=""),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("subject_id",)),)),
)


class IntelligenceStore:
    MAX_PAGE = MAX_PAGE

    def __init__(self, repositories: Any, *,
                 namespace: str = "intelligence") -> None:
        self._factory = repositories
        self._ns = namespace
        self._repos: dict[str, Any] = {}

    def repo(self, table: str) -> Any:
        if table in self._repos:
            return self._repos[table]
        schema = next((s for s in SCHEMAS if s.name == table), None)
        if schema is None:
            raise KeyError(f"unknown intelligence table {table!r}")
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

    def insert_run(self, row: Mapping[str, Any]) -> dict:
        return self.repo("intelligence_agent_runs").insert(dict(row))

    def list_runs(self, *, agent_id: str = "", subject_id: str = "",
                  limit: int = 100) -> list[dict]:
        filters = []
        if agent_id:
            filters.append(FilterSpec("agent_id", value=agent_id))
        if subject_id:
            filters.append(FilterSpec("subject_id", value=subject_id))
        return self.repo("intelligence_agent_runs").list(
            filters=tuple(filters), sorts=(),
            limit=min(limit or MAX_PAGE, MAX_PAGE))

    def insert_synthesis(self, row: Mapping[str, Any]) -> dict:
        return self.repo("intelligence_syntheses").insert(dict(row))

    def list_syntheses(self, *, subject_id: str = "",
                       limit: int = 50) -> list[dict]:
        filters: Sequence[FilterSpec] = ()
        if subject_id:
            filters = (FilterSpec("subject_id", value=subject_id),)
        return self.repo("intelligence_syntheses").list(
            filters=filters, sorts=(),
            limit=min(limit or MAX_PAGE, MAX_PAGE))

    def insert_mission(self, row: Mapping[str, Any]) -> dict:
        return self.repo("intelligence_missions").insert(dict(row))

    def get_mission(self, mission_id: str) -> dict | None:
        return self.repo("intelligence_missions").get(mission_id)

    def list_missions(self, *, subject_id: str = "",
                      limit: int = 50) -> list[dict]:
        filters: Sequence[FilterSpec] = ()
        if subject_id:
            filters = (FilterSpec("subject_id", value=subject_id),)
        return self.repo("intelligence_missions").list(
            filters=filters, sorts=(),
            limit=min(limit or MAX_PAGE, MAX_PAGE))
