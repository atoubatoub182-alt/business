"""Research persistence (namespace ``research``) — notes/theses,
runs, reports. Reuses omar_data repositories."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from omar_data.types import ColumnDef, FilterSpec, IndexDef, TableSchema

__all__ = ["ResearchStore", "SCHEMAS", "MAX_PAGE"]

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
    _t("research_objects",
       ColumnDef("object_id", "TEXT", primary_key=True),
       ColumnDef("kind", "TEXT", nullable=False),   # note | thesis
       ColumnDef("subject_id", "TEXT", nullable=False),
       ColumnDef("title", "TEXT", default=""),
       ColumnDef("body", "TEXT", default=""),
       ColumnDef("status", "TEXT", default="draft"),
       ColumnDef("tags_json", "TEXT", default="[]"),
       ColumnDef("evidence_refs_json", "TEXT", default="[]"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       indexes=(
           IndexDef(("subject_id",)),
           IndexDef(("kind",)),
       )),
    _t("research_runs",
       ColumnDef("run_id", "TEXT", primary_key=True),
       ColumnDef("workflow", "TEXT", nullable=False),
       ColumnDef("subject_id", "TEXT", nullable=False),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("run_json", "TEXT", nullable=False),
       ColumnDef("started_at", "TEXT", nullable=False),
       ColumnDef("finished_at", "TEXT", default=""),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("subject_id",)),)),
    _t("research_reports",
       ColumnDef("report_id", "TEXT", primary_key=True),
       ColumnDef("subject_id", "TEXT", nullable=False),
       ColumnDef("title", "TEXT", default=""),
       ColumnDef("report_json", "TEXT", nullable=False),
       ColumnDef("rendered_md", "TEXT", default=""),
       ColumnDef("complete", "INTEGER", default=0),
       ColumnDef("run_id", "TEXT", default=""),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("subject_id",)),)),
)


class ResearchStore:
    MAX_PAGE = MAX_PAGE

    def __init__(self, repositories: Any, *,
                 namespace: str = "research") -> None:
        self._factory = repositories
        self._ns = namespace
        self._repos: dict[str, Any] = {}

    def repo(self, table: str) -> Any:
        if table in self._repos:
            return self._repos[table]
        schema = next((s for s in SCHEMAS if s.name == table), None)
        if schema is None:
            raise KeyError(f"unknown research table {table!r}")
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

    # -- objects ----------------------------------------------------------
    def insert_object(self, row: Mapping[str, Any]) -> dict:
        return self.repo("research_objects").insert(dict(row))

    def get_object(self, object_id: str) -> dict | None:
        return self.repo("research_objects").get(object_id)

    def update_object(self, object_id: str,
                      changes: Mapping[str, Any]) -> dict:
        return self.repo("research_objects").update(
            object_id, dict(changes))

    def list_objects(self, *, filters: Sequence[FilterSpec] = (),
                     limit: int = 100) -> list[dict]:
        return self.repo("research_objects").list(
            filters=filters, sorts=(),
            limit=min(limit or MAX_PAGE, MAX_PAGE))

    # -- runs ---------------------------------------------------------------
    def insert_run(self, row: Mapping[str, Any]) -> dict:
        return self.repo("research_runs").insert(dict(row))

    def get_run(self, run_id: str) -> dict | None:
        return self.repo("research_runs").get(run_id)

    def list_runs(self, *, subject_id: str = "",
                  limit: int = 50) -> list[dict]:
        filters: Sequence[FilterSpec] = ()
        if subject_id:
            filters = (FilterSpec("subject_id", value=subject_id),)
        return self.repo("research_runs").list(
            filters=filters, sorts=(),
            limit=min(limit or MAX_PAGE, MAX_PAGE))

    # -- reports ------------------------------------------------------------
    def insert_report(self, row: Mapping[str, Any]) -> dict:
        return self.repo("research_reports").insert(dict(row))

    def get_report(self, report_id: str) -> dict | None:
        return self.repo("research_reports").get(report_id)

    def list_reports(self, *, subject_id: str = "",
                     limit: int = 50) -> list[dict]:
        filters: Sequence[FilterSpec] = ()
        if subject_id:
            filters = (FilterSpec("subject_id", value=subject_id),)
        return self.repo("research_reports").list(
            filters=filters, sorts=(),
            limit=min(limit or MAX_PAGE, MAX_PAGE))
