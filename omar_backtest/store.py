"""Backtest persistence — namespace ``backtest``."""

from __future__ import annotations

import json
from typing import Any, Mapping

from omar_data.module import RepositoryFactory
from omar_data.types import ColumnDef, FilterSpec, IndexDef, TableSchema

MAX_PAGE = 500

SCHEMAS: tuple[TableSchema, ...] = (
    TableSchema(
        name="backtest_runs",
        columns=(
            ColumnDef("namespace", "TEXT", nullable=False),
            ColumnDef("run_id", "TEXT", primary_key=True),
            ColumnDef("strategy_id", "TEXT", nullable=False),
            ColumnDef("strategy_version", "TEXT", nullable=False),
            ColumnDef("snapshot_id", "TEXT", default=""),
            ColumnDef("status", "TEXT", nullable=False),
            ColumnDef("created_at", "TEXT", nullable=False),
            ColumnDef("config_json", "TEXT", nullable=False,
                      default="{}"),
            ColumnDef("result_json", "TEXT", nullable=False,
                      default="{}"),
            ColumnDef("metrics_json", "TEXT", default="{}"),
            ColumnDef("warnings_json", "TEXT", default="[]"),
            ColumnDef("version", "INTEGER", nullable=False,
                      default=1),
        ),
        indexes=(IndexDef(("strategy_id", "created_at")),
                 IndexDef(("status",))),
        version_column="version",
    ),
)


class BacktestStore:
    MAX_PAGE = MAX_PAGE

    def __init__(self, repositories: RepositoryFactory,
                 *, namespace: str = "backtest") -> None:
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

    def put_run(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("backtest_runs").insert(dict(row))

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        return self.repo("backtest_runs").get(run_id)

    def list_runs(self, *, strategy_id: str | None = None,
                  limit: int = MAX_PAGE) -> list[dict[str, Any]]:
        filters: list[FilterSpec] = []
        if strategy_id:
            filters.append(FilterSpec("strategy_id",
                                      value=strategy_id))
        return self.repo("backtest_runs").list(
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
