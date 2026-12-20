"""Experiment persistence — namespace ``experiments``."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from omar_data.module import RepositoryFactory
from omar_data.types import ColumnDef, FilterSpec, IndexDef, TableSchema

MAX_PAGE = 500

SCHEMAS: tuple[TableSchema, ...] = (
    TableSchema(
        name="experiments",
        columns=(
            ColumnDef("namespace", "TEXT", nullable=False),
            ColumnDef("experiment_id", "TEXT", primary_key=True),
            ColumnDef("name", "TEXT", nullable=False),
            ColumnDef("group_id", "TEXT", default=""),
            ColumnDef("strategy_id", "TEXT", nullable=False),
            ColumnDef("strategy_version", "TEXT", default=""),
            ColumnDef("template", "TEXT", default=""),
            ColumnDef("params_json", "TEXT", default="{}"),
            ColumnDef("snapshot_id", "TEXT", default=""),
            ColumnDef("universe_json", "TEXT", default="[]"),
            ColumnDef("start", "TEXT", default=""),
            ColumnDef("end", "TEXT", default=""),
            ColumnDef("sim_config_json", "TEXT", default="{}"),
            ColumnDef("cost_model_json", "TEXT", default="{}"),
            ColumnDef("random_seed", "INTEGER", default=0),
            ColumnDef("software_version", "TEXT", default=""),
            ColumnDef("status", "TEXT", nullable=False,
                      default="created"),
            ColumnDef("created_at", "TEXT", nullable=False),
            ColumnDef("started_at", "TEXT", default=""),
            ColumnDef("completed_at", "TEXT", default=""),
            ColumnDef("run_id", "TEXT", default=""),
            ColumnDef("result_json", "TEXT", default="{}"),
            ColumnDef("warnings_json", "TEXT", default="[]"),
            ColumnDef("error", "TEXT", default=""),
            ColumnDef("version", "INTEGER", nullable=False,
                      default=1),
        ),
        indexes=(IndexDef(("strategy_id",)),
                 IndexDef(("group_id",)),
                 IndexDef(("status",))),
        version_column="version",
    ),
)


class ExperimentStore:
    MAX_PAGE = MAX_PAGE

    def __init__(self, repositories: RepositoryFactory,
                 *, namespace: str = "experiments") -> None:
        self._factory = repositories
        self._ns = namespace
        self._repos: dict[str, Any] = {}

    def repo(self, table: str) -> Any:
        if table in self._repos:
            return self._repos[table]
        schema = next(s for s in SCHEMAS if s.name == table)
        repo = self._factory.create(schema, namespace=self._ns)
        self._repos[table] = repo
        return repo

    def ensure_schemas(self) -> None:
        for s in SCHEMAS:
            self.repo(s.name)

    def put(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("experiments").insert(dict(row))

    def update(self, experiment_id: str,
               changes: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("experiments").update(
            experiment_id, dict(changes))

    def get(self, experiment_id: str) -> dict[str, Any] | None:
        return self.repo("experiments").get(experiment_id)

    def list(self, *, group_id: str | None = None,
             strategy_id: str | None = None,
             status: str | None = None,
             limit: int = MAX_PAGE) -> list[dict[str, Any]]:
        filters: list[FilterSpec] = []
        for col, val in (("group_id", group_id),
                         ("strategy_id", strategy_id),
                         ("status", status)):
            if val:
                filters.append(FilterSpec(col, value=val))
        return self.repo("experiments").list(
            filters=filters, sorts=[], limit=limit)

    @staticmethod
    def dumps(v: Any) -> str:
        return json.dumps(v, sort_keys=True, default=str)

    @staticmethod
    def loads(s: str, default: Any) -> Any:
        if not s:
            return default
        try:
            return json.loads(s)
        except (TypeError, ValueError):
            return default


def loads(s: str, default: Any = None) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default


def dumps(v: Any) -> str:
    return json.dumps(v, sort_keys=True, default=str)
