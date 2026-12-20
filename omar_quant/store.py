"""Quant persistence — tables over ``omar_data`` (namespace
``quant``): dataset snapshots and versioned strategy specs."""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from omar_data.module import RepositoryFactory
from omar_data.types import ColumnDef, FilterSpec, IndexDef, TableSchema

MAX_PAGE = 500

SCHEMAS: tuple[TableSchema, ...] = (
    TableSchema(
        name="quant_snapshots",
        columns=(
            ColumnDef("namespace", "TEXT", nullable=False),
            ColumnDef("snapshot_id", "TEXT", primary_key=True),
            ColumnDef("created_at", "TEXT", nullable=False),
            ColumnDef("interval", "TEXT", nullable=False),
            ColumnDef("start", "TEXT", nullable=False),
            ColumnDef("end", "TEXT", nullable=False),
            ColumnDef("instruments_json", "TEXT", nullable=False,
                      default="[]"),
            ColumnDef("content_hash", "TEXT", nullable=False, default=""),
            ColumnDef("providers_json", "TEXT", default="[]"),
            ColumnDef("currencies_json", "TEXT", default="[]"),
            ColumnDef("bar_count", "INTEGER", default=0),
            ColumnDef("warnings_json", "TEXT", default="[]"),
            ColumnDef("detail_json", "TEXT", default="{}"),
            ColumnDef("version", "INTEGER", nullable=False, default=1),
        ),
        indexes=(IndexDef(("created_at",)),
                 IndexDef(("content_hash",))),
        version_column="version",
    ),
    TableSchema(
        name="quant_strategies",
        columns=(
            ColumnDef("namespace", "TEXT", nullable=False),
            ColumnDef("strategy_pk", "TEXT", primary_key=True),
            ColumnDef("strategy_id", "TEXT", nullable=False),
            ColumnDef("version", "TEXT", nullable=False),
            ColumnDef("name", "TEXT", nullable=False),
            ColumnDef("state", "TEXT", nullable=False, default="draft"),
            ColumnDef("spec_json", "TEXT", nullable=False),
            ColumnDef("validation_json", "TEXT", default="{}"),
            ColumnDef("created_at", "TEXT", nullable=False),
            ColumnDef("updated_at", "TEXT", nullable=False),
            ColumnDef("version_col", "INTEGER", nullable=False,
                      default=1),
        ),
        indexes=(IndexDef(("strategy_id", "version")),
                 IndexDef(("state",))),
        version_column="version_col",
    ),
)


class QuantStore:
    MAX_PAGE = MAX_PAGE

    def __init__(self, repositories: RepositoryFactory,
                 *, namespace: str = "quant") -> None:
        self._factory = repositories
        self._ns = namespace
        self._repos: dict[str, Any] = {}

    def repo(self, table: str) -> Any:
        if table in self._repos:
            return self._repos[table]
        schema = next((s for s in SCHEMAS if s.name == table), None)
        if schema is None:
            raise KeyError(f"unknown quant table {table!r}")
        repo = self._factory.create(schema, namespace=self._ns)
        self._repos[table] = repo
        return repo

    def ensure_schemas(self) -> None:
        for s in SCHEMAS:
            self.repo(s.name)

    # -- snapshots --------------------------------------------------------
    def put_snapshot(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("quant_snapshots").insert(dict(row))

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        return self.repo("quant_snapshots").get(snapshot_id)

    def list_snapshots(self, *, limit: int = MAX_PAGE
                       ) -> list[dict[str, Any]]:
        return self.repo("quant_snapshots").list(
            sorts=[], limit=limit)

    # -- strategies -------------------------------------------------------
    @staticmethod
    def strategy_pk(strategy_id: str, version: str) -> str:
        return f"{strategy_id}@{version}"

    def put_strategy(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("quant_strategies").insert(dict(row))

    def update_strategy(self, strategy_id: str, version: str,
                        changes: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("quant_strategies").update(
            self.strategy_pk(strategy_id, version), dict(changes))

    def get_strategy(self, strategy_id: str,
                     version: str | None = None) -> dict[str, Any] | None:
        if version is not None:
            return self.repo("quant_strategies").get(
                self.strategy_pk(strategy_id, version))
        rows = self.repo("quant_strategies").list(
            filters=[FilterSpec("strategy_id", value=strategy_id)],
            sorts=[], limit=MAX_PAGE)
        if not rows:
            return None
        # latest by created_at/updated_at (string ISO order)
        rows.sort(key=lambda r: (str(r.get("created_at", "")),
                                 str(r.get("updated_at", ""))))
        return rows[-1]

    def list_strategies(self, *, state: str | None = None,
                        limit: int = MAX_PAGE
                        ) -> list[dict[str, Any]]:
        filters: list[FilterSpec] = []
        if state:
            filters.append(FilterSpec("state", value=state))
        return self.repo("quant_strategies").list(
            filters=filters, sorts=[], limit=limit)


def loads(s: str, default: Any) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default
