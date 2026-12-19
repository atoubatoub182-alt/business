"""Finance persistence — 4 tables over ``omar_data`` (namespace
``finance``). No second engine; ISO-8601 UTC timestamps; optimistic
concurrency via ``version`` on the instrument row."""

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
    _t("finance_instruments",
       ColumnDef("instrument_id", "TEXT", primary_key=True),
       ColumnDef("symbol", "TEXT", nullable=False),
       ColumnDef("norm_symbol", "TEXT", nullable=False),
       ColumnDef("search_key", "TEXT", nullable=False),
       ColumnDef("asset_class", "TEXT", nullable=False),
       ColumnDef("exchange", "TEXT", nullable=False, default=""),
       ColumnDef("market", "TEXT", default=""),
       ColumnDef("country", "TEXT", default=""),
       ColumnDef("name", "TEXT", default=""),
       ColumnDef("quote_currency", "TEXT", default=""),
       ColumnDef("base_currency", "TEXT", default=""),
       ColumnDef("sector", "TEXT", default=""),
       ColumnDef("industry", "TEXT", default=""),
       ColumnDef("status", "TEXT", nullable=False, default="active"),
       ColumnDef("identifiers_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("provider_symbols_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("aliases_json", "TEXT", nullable=False, default="[]"),
       ColumnDef("metadata_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("memory_entity_id", "TEXT", default=""),
       ColumnDef("evidence_refs_json", "TEXT", nullable=False, default="[]"),
       ColumnDef("status_reason", "TEXT", default=""),
       ColumnDef("status_changed_at", "TEXT", default=""),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(
           IndexDef(("norm_symbol",)),
           IndexDef(("search_key",)),
           IndexDef(("asset_class", "status")),
           IndexDef(("exchange", "norm_symbol")),
           IndexDef(("status",)),
           IndexDef(("name",)),
       ),
       versioned=True),
    _t("finance_symbol_history",
       ColumnDef("change_id", "TEXT", primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("old_symbol", "TEXT", nullable=False),
       ColumnDef("new_symbol", "TEXT", nullable=False),
       ColumnDef("effective_from", "TEXT", default=""),
       ColumnDef("reason", "TEXT", default=""),
       ColumnDef("source_ref", "TEXT", default=""),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("instrument_id",)),
                IndexDef(("new_symbol",)))),
    _t("finance_instrument_revisions",
       ColumnDef("revision_id", "TEXT", primary_key=True),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False),
       ColumnDef("changed_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("snapshot_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("actor", "TEXT", default="api"),
       ColumnDef("reason", "TEXT", default=""),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("instrument_id", "version")),)),
    _t("finance_provider_symbols",
       ColumnDef("map_id", "TEXT", primary_key=True),
       ColumnDef("provider_id", "TEXT", nullable=False),
       ColumnDef("provider_symbol", "TEXT", nullable=False),
       ColumnDef("instrument_id", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("provider_id", "provider_symbol")),
                IndexDef(("instrument_id",)))),
)


class FinanceStore:
    """Repositories for the finance namespace (lazy DDL on first use)."""

    MAX_PAGE = MAX_PAGE

    def __init__(self, repositories: RepositoryFactory,
                 *, namespace: str = "finance") -> None:
        self._factory = repositories
        self._ns = namespace
        self._repos: dict[str, Any] = {}

    def repo(self, table: str) -> Any:
        if table in self._repos:
            return self._repos[table]
        schema = next((s for s in SCHEMAS if s.name == table), None)
        if schema is None:
            raise KeyError(f"unknown finance table {table!r}")
        repo = self._factory.create(schema, namespace=self._ns)
        self._repos[table] = repo
        return repo

    def ensure_schemas(self) -> None:
        for s in SCHEMAS:
            self.repo(s.name)

    # -- instruments ------------------------------------------------------
    def insert_instrument(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("finance_instruments").insert(dict(row))

    def get_instrument(self, instrument_id: str) -> dict[str, Any] | None:
        return self.repo("finance_instruments").get(instrument_id)

    def update_instrument(self, instrument_id: str,
                          changes: Mapping[str, Any],
                          *, expected_version: int | None = None
                          ) -> dict[str, Any]:
        return self.repo("finance_instruments").update(
            instrument_id, dict(changes), expected_version=expected_version)

    def patch_instrument(self, instrument_id: str,
                         changes: Mapping[str, Any]) -> None:
        """Internal bookkeeping write (linkage fields) — does NOT
        consume a user-visible version or trip OCC."""
        if not changes:
            return
        repo = self.repo("finance_instruments")
        cols = [c for c in changes]
        for c in cols:
            if c not in {"memory_entity_id", "evidence_refs_json"}:
                raise KeyError(f"patch field not allowed: {c}")
        sets = ", ".join(f"{c} = ?" for c in cols)
        sql = (f"UPDATE finance_instruments SET {sets} "
               f"WHERE instrument_id = ? AND namespace = ?")
        repo._exec(sql, [changes[c] for c in cols] +  # noqa: SLF001
                   [instrument_id, self._ns],
                   table="finance_instruments")  # noqa: SLF001

    def list_instruments(self, *, filters: Sequence[FilterSpec] = (),
                         sorts: Sequence[SortSpec] = (),
                         limit: int | None = None, offset: int = 0
                         ) -> list[dict[str, Any]]:
        return self.repo("finance_instruments").list(
            filters=filters, sorts=sorts,
            limit=min(limit or MAX_PAGE, MAX_PAGE), offset=offset)

    def count_instruments(self, *, filters: Sequence[FilterSpec] = ()
                          ) -> int:
        return self.repo("finance_instruments").count(filters)

    # -- provider map -----------------------------------------------------
    def upsert_provider_symbol(self, provider_id: str,
                               provider_symbol: str,
                               instrument_id: str) -> dict[str, Any]:
        repo = self.repo("finance_provider_symbols")
        map_id = f"{provider_id}:{provider_symbol}".upper()[:96]
        existing = repo.get(map_id)
        if existing is not None:
            if existing["instrument_id"] != instrument_id:
                return existing       # conflict — caller inspects
            return existing
        from .models import utcnow_iso
        return repo.insert({
            "map_id": map_id, "provider_id": provider_id,
            "provider_symbol": provider_symbol,
            "instrument_id": instrument_id,
            "created_at": utcnow_iso(),
        })

    def find_by_provider_symbol(self, provider_id: str,
                                provider_symbol: str) -> dict[str, Any] | None:
        rows = self.repo("finance_provider_symbols").list(filters=[
            FilterSpec("provider_id", value=provider_id),
            FilterSpec("provider_symbol", value=provider_symbol),
        ], limit=2)
        if not rows:
            return None
        return rows[0]

    def provider_symbols_for(self, instrument_id: str) -> list[dict[str, Any]]:
        return self.repo("finance_provider_symbols").list(filters=[
            FilterSpec("instrument_id", value=instrument_id)])

    # -- history / revisions --------------------------------------------
    def add_symbol_change(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("finance_symbol_history").insert(dict(row))

    def symbol_history(self, instrument_id: str) -> list[dict[str, Any]]:
        return self.repo("finance_symbol_history").list(
            filters=[FilterSpec("instrument_id", value=instrument_id)],
            sorts=[SortSpec("created_at", descending=True)],
            limit=MAX_PAGE)

    def add_revision(self, row: Mapping[str, Any]) -> dict[str, Any]:
        return self.repo("finance_instrument_revisions").insert(dict(row))

    def revisions(self, instrument_id: str,
                  *, limit: int = 50) -> list[dict[str, Any]]:
        return self.repo("finance_instrument_revisions").list(
            filters=[FilterSpec("instrument_id", value=instrument_id)],
            sorts=[SortSpec("version", descending=True)],
            limit=min(limit, MAX_PAGE))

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
