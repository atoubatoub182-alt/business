"""Analysis persistence (namespace ``analysis``) — fundamental,
valuation and macro relationship reports.

Reuses omar_data repositories (no second database framework);
same store pattern as ``omar_finance.store``.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from omar_data.types import ColumnDef, FilterSpec, IndexDef, TableSchema

__all__ = ["AnalysisStore", "SCHEMAS"]


def _t(name: str, *cols: ColumnDef,
       indexes: tuple[IndexDef, ...] = ()) -> TableSchema:
    return TableSchema(
        name=name,
        columns=(ColumnDef("namespace", "TEXT", nullable=False), *cols),
        indexes=tuple(indexes),
        version_column=None,
    )


SCHEMAS: tuple[TableSchema, ...] = (
    _t("analysis_fundamental_reports",
       ColumnDef("id", "TEXT", nullable=False, primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("report_json", "TEXT", nullable=False),
       ColumnDef("completeness", "REAL"),
       ColumnDef("computed_at", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       indexes=(IndexDef(("instrument_id",)),)),
    _t("analysis_valuation_reports",
       ColumnDef("id", "TEXT", nullable=False, primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("kind", "TEXT", nullable=False),
       ColumnDef("report_json", "TEXT", nullable=False),
       ColumnDef("computed_at", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       indexes=(IndexDef(("instrument_id", "kind")),)),
    _t("analysis_macro_relationships",
       ColumnDef("id", "TEXT", nullable=False, primary_key=True),
       ColumnDef("rel_class", "TEXT", nullable=False),
       ColumnDef("series_json", "TEXT", nullable=False, default="[]"),
       ColumnDef("report_json", "TEXT", nullable=False),
       ColumnDef("status", "TEXT", nullable=False, default=""),
       ColumnDef("computed_at", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       indexes=(IndexDef(("rel_class",)),)),
)


class AnalysisStore:
    """Repositories for the analysis namespace (lazy DDL)."""

    MAX_PAGE = 500

    def __init__(self, repositories: Any, *,
                 namespace: str = "analysis") -> None:
        self._factory = repositories
        self._ns = namespace
        self._repos: dict[str, Any] = {}

    def repo(self, table: str) -> Any:
        if table in self._repos:
            return self._repos[table]
        schema = next((s for s in SCHEMAS if s.name == table), None)
        if schema is None:
            raise KeyError(f"unknown analysis table {table!r}")
        repo = self._factory.create(schema, namespace=self._ns)
        self._repos[table] = repo
        return repo

    def ensure_schemas(self) -> None:
        for s in SCHEMAS:
            self.repo(s.name)

    # -- static json helpers ---------------------------------------------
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

    # -- fundamental ------------------------------------------------------
    def insert_fundamental(self, row: Mapping[str, Any]) -> dict:
        return self.repo("analysis_fundamental_reports").insert(
            dict(row))

    def list_fundamentals(self, *, instrument_id: str = "",
                          limit: int = 50) -> list[dict]:
        filters: Sequence[FilterSpec] = ()
        if instrument_id:
            filters = (FilterSpec("instrument_id",
                                  value=instrument_id),)
        return self.repo("analysis_fundamental_reports").list(
            filters=filters, sorts=(),
            limit=min(limit, self.MAX_PAGE))

    # -- valuation --------------------------------------------------------
    def insert_valuation(self, row: Mapping[str, Any]) -> dict:
        return self.repo("analysis_valuation_reports").insert(
            dict(row))

    def list_valuations(self, *, instrument_id: str = "",
                        kind: str = "", limit: int = 50) -> list[dict]:
        filters = []
        if instrument_id:
            filters.append(FilterSpec("instrument_id",
                                      value=instrument_id))
        if kind:
            filters.append(FilterSpec("kind", value=kind))
        return self.repo("analysis_valuation_reports").list(
            filters=tuple(filters), sorts=(),
            limit=min(limit, self.MAX_PAGE))

    # -- macro ------------------------------------------------------------
    def insert_relationship(self, row: Mapping[str, Any]) -> dict:
        return self.repo("analysis_macro_relationships").insert(
            dict(row))

    def list_relationships(self, *, rel_class: str = "",
                           limit: int = 100) -> list[dict]:
        filters: Sequence[FilterSpec] = ()
        if rel_class:
            filters = (FilterSpec("rel_class", value=rel_class),)
        return self.repo("analysis_macro_relationships").list(
            filters=filters, sorts=(),
            limit=min(limit, self.MAX_PAGE))
