"""Repository layer: generic, typed data access over ``TableSchema``.

Business code never writes SQL — it declares a :class:`TableSchema`
once and goes through this layer. Every statement is parameterised;
every identifier comes from the schema (validated lowercase
snake_case), so there is no injection surface. Namespace isolation is
enforced: a repository instance is bound to ONE namespace and every
statement carries it.

Features: CRUD, bulk insert/update, pagination, whitelisted
filter/sort, optimistic concurrency (version column), soft delete,
consistent typed errors mapped from the backend.
"""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

from .database import DatabaseEngine
from .errors import (
    DataConflictError,
    DataError,
    DataIntegrityError,
    DataNotFoundError,
    DataValidationError,
)

if TYPE_CHECKING:  # pragma: no cover - import cycle guard
    from .security import ResourceLimits
from .types import (
    ColumnDef,
    FilterOp,
    FilterSpec,
    PageRequest,
    PageResult,
    SortSpec,
    TableSchema,
    validate_namespace,
)

__all__ = ["Repository", "RowNotFound"]


class RowNotFound(DataNotFoundError):
    """Raised by ``get_or_raise`` / ``update_or_raise``."""


def _map_sqlite_error(exc: Exception, *, table: str) -> DataError:
    """Translate backend errors into the typed data-error family."""
    if isinstance(exc, DataError):
        return exc
    if isinstance(exc, sqlite3.IntegrityError):
        msg = str(exc).lower()
        if "unique" in msg:
            return DataIntegrityError(
                f"unique constraint violated on {table!r}: {exc}",
                code="UNIQUE_VIOLATION",
                context={"table": table},
            )
        if "foreign key" in msg:
            return DataIntegrityError(
                f"foreign key constraint violated on {table!r}: {exc}",
                code="FOREIGN_KEY_VIOLATION",
                context={"table": table},
            )
        if "not null" in msg:
            return DataIntegrityError(
                f"not-null constraint violated on {table!r}: {exc}",
                code="NOT_NULL_VIOLATION",
                context={"table": table},
            )
        return DataIntegrityError(
            f"constraint violated on {table!r}: {exc}",
            context={"table": table},
        )
    if isinstance(exc, sqlite3.OperationalError):
        return DataValidationError(
            f"statement rejected on {table!r}: {exc}",
            context={"table": table},
        )
    return DataError(
        f"repository operation failed on {table!r}: {exc}",
        code="REPOSITORY_ERROR",
        context={"table": table},
    )


class Repository:
    """Schema-driven CRUD/pagination over one table + one namespace."""

    def __init__(
        self,
        engine: DatabaseEngine,
        schema: TableSchema,
        *,
        namespace: str = "default",
        soft_delete_default: bool = True,
        limits: "ResourceLimits | None" = None,
    ) -> None:
        self._engine = engine
        self._schema = schema
        self._ns = validate_namespace(namespace)
        self._soft_default = bool(soft_delete_default)
        self._limits = limits
        self._validate_special_columns()

    # -- properties -------------------------------------------------------
    @property
    def schema(self) -> TableSchema:
        return self._schema

    @property
    def namespace(self) -> str:
        return self._ns

    @property
    def table(self) -> str:
        return self._schema.name

    def _validate_special_columns(self) -> None:
        s = self._schema
        if s.namespace_column is None:
            raise DataValidationError(
                "repository requires a namespace column for isolation",
                context={"table": s.name},
            )
        if s.version_column is not None:
            col = s.column(s.version_column)
            if col.sql_type != "INTEGER":
                raise DataValidationError(
                    "version column must be INTEGER for OCC",
                    context={"table": s.name, "column": col.name},
                )

    # -- SQL builders (identifiers only from schema; values bound) -------
    def _ns_clause(self) -> str:
        col = self._schema.namespace_column
        assert col is not None
        return f"{col} = ?"

    def _live_clause(self, *, include_deleted: bool) -> str:
        if include_deleted:
            return "1=1"
        sd = self._schema.soft_delete_column
        if sd is None:
            return "1=1"
        return f"{sd} IS NULL"

    @staticmethod
    def _placeholder(value: Any) -> str:
        if isinstance(value, (list, tuple, set, frozenset)):
            return ",".join("?" * len(value))
        return "?"

    def _filter_sql(
        self, filters: Sequence[FilterSpec]
    ) -> tuple[str, list[Any]]:
        parts: list[str] = []
        values: list[Any] = []
        for f in filters:
            # column already validated (regex) in FilterSpec.__post_init__
            col = f.column
            if not self._schema.has_column(col):
                raise DataValidationError(
                    f"filter on unknown column {col!r}",
                    context={"table": self._schema.name, "column": col},
                )
            if f.op == FilterOp.EQ:
                parts.append(f"{col} = ?")
                values.append(f.value)
            elif f.op == FilterOp.NE:
                parts.append(f"{col} IS NOT ?")
                values.append(f.value)
            elif f.op == FilterOp.LT:
                parts.append(f"{col} < ?")
                values.append(f.value)
            elif f.op == FilterOp.LTE:
                parts.append(f"{col} <= ?")
                values.append(f.value)
            elif f.op == FilterOp.GT:
                parts.append(f"{col} > ?")
                values.append(f.value)
            elif f.op == FilterOp.GTE:
                parts.append(f"{col} >= ?")
                values.append(f.value)
            elif f.op == FilterOp.IN:
                if len(f.value) == 0:
                    parts.append("0=1")  # empty IN -> no rows
                else:
                    parts.append(
                        f"{col} IN ({self._placeholder(f.value)})"
                    )
                    values.extend(f.value)
            elif f.op == FilterOp.LIKE:
                parts.append(f"{col} LIKE ?")
                values.append(f.value)
            elif f.op == FilterOp.IS_NULL:
                parts.append(f"{col} IS NULL")
            elif f.op == FilterOp.NOT_NULL:
                parts.append(f"{col} IS NOT NULL")
        return (" AND ".join(parts), values)

    @staticmethod
    def _order_sql(
        sorts: Sequence[SortSpec], *, default: str | None = None
    ) -> str:
        if not sorts:
            return f" ORDER BY {default}" if default else ""
        bits = []
        for s in sorts:
            bits.append(f"{s.column} {'DESC' if s.descending else 'ASC'}")
        return " ORDER BY " + ", ".join(bits)

    def _exec(self, sql: str, params: Sequence[Any], *, table: str) -> Any:
        try:
            return self._engine.execute(sql, params)
        except DataError:
            raise
        except Exception as exc:  # noqa: BLE001 - typed translation
            raise _map_sqlite_error(exc, table=table) from exc

    # -- write helpers ----------------------------------------------------
    def _coerce(self, column: ColumnDef, value: Any) -> Any:
        if value is None:
            if not column.nullable and not column.primary_key:
                raise DataValidationError(
                    f"column {column.name!r} may not be NULL",
                    context={"table": self._schema.name,
                             "column": column.name},
                )
            return None
        t = column.sql_type
        if t == "INTEGER":
            if isinstance(value, bool):
                return int(value)
            if isinstance(value, int):
                return value
            raise DataValidationError(
                f"column {column.name!r} requires INTEGER",
                context={"table": self._schema.name,
                         "column": column.name,
                         "got": type(value).__name__},
            )
        if t == "REAL":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise DataValidationError(
                    f"column {column.name!r} requires REAL",
                    context={"table": self._schema.name,
                             "column": column.name,
                             "got": type(value).__name__},
                )
            return float(value)
        if t == "BLOB":
            if not isinstance(value, (bytes, bytearray, memoryview)):
                raise DataValidationError(
                    f"column {column.name!r} requires BLOB bytes",
                    context={"table": self._schema.name,
                             "column": column.name,
                             "got": type(value).__name__},
                )
            return bytes(value)
        # TEXT (default) — reject non-strings loudly (no silent str())
        if not isinstance(value, str):
            raise DataValidationError(
                f"column {column.name!r} requires TEXT",
                context={"table": self._schema.name,
                         "column": column.name,
                         "got": type(value).__name__},
            )
        return value

    def _prepare(
        self, data: Mapping[str, Any], *, partial: bool
    ) -> dict[str, Any]:
        s = self._schema
        known = set(s.column_names)
        unknown = sorted(set(data) - known)
        if unknown:
            raise DataValidationError(
                f"unknown column(s) for table {s.name!r}",
                context={"table": s.name, "unknown": unknown},
            )
        out: dict[str, Any] = {}
        for name, value in data.items():
            out[name] = self._coerce(s.column(name), value)
        if not partial:
            for col in s.columns:
                if col.name in out:
                    continue
                if col.primary_key:
                    raise DataValidationError(
                        f"primary key {col.name!r} is required",
                        context={"table": s.name, "column": col.name},
                    )
                if not col.nullable and col.default is None:
                    raise DataValidationError(
                        f"required column {col.name!r} missing",
                        context={"table": s.name, "column": col.name},
                    )
        return out

    # -- CRUD -------------------------------------------------------------
    def insert(self, data: Mapping[str, Any]) -> dict[str, Any]:
        """Insert one row into this repository's namespace.

        The namespace column is stamped BEFORE validation so it can be
        declared NOT NULL — callers cannot insert into another
        namespace (isolation enforced, not advisory).
        """
        s = self._schema
        payload = dict(data)
        if s.namespace_column:
            payload[s.namespace_column] = self._ns
        row = self._prepare(payload, partial=False)
        cols = list(row)
        sql = (
            f"INSERT INTO {s.name} ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' for _ in cols)})"
        )
        self._exec(sql, [row[c] for c in cols], table=s.name)
        pk = s.primary_key
        return self.get(row[pk])  # type: ignore[return-value]

    def insert_many(
        self, rows: Iterable[Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        """Insert many rows atomically (single transaction)."""
        materialised = list(rows)
        if not materialised:
            return []
        if self._limits is not None:
            self._limits.check_row_count(len(materialised))
        out: list[dict[str, Any]] = []
        with self._engine.transaction():
            for r in materialised:
                out.append(self.insert(r))
        return out

    def get(
        self, pk: Any, *, include_deleted: bool = False
    ) -> dict[str, Any] | None:
        s = self._schema
        sql = (
            f"SELECT * FROM {s.name} WHERE {s.primary_key} = ? "
            f"AND {self._ns_clause()} AND {self._live_clause(include_deleted=include_deleted)}"
        )
        try:
            rows = self._engine.query(sql, (pk, self._ns))
        except DataError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _map_sqlite_error(exc, table=s.name) from exc
        return rows[0] if rows else None

    def get_or_raise(
        self, pk: Any, *, include_deleted: bool = False
    ) -> dict[str, Any]:
        row = self.get(pk, include_deleted=include_deleted)
        if row is None:
            raise RowNotFound(
                f"row {pk!r} not found in {s_name(self._schema)}"
                + ("" if include_deleted else " (or soft-deleted)"),
                context={"table": self._schema.name, "pk": repr(pk)},
            )
        return row

    def exists(self, pk: Any, *, include_deleted: bool = False) -> bool:
        return self.get(pk, include_deleted=include_deleted) is not None

    def update(
        self,
        pk: Any,
        changes: Mapping[str, Any],
        *,
        expected_version: int | None = None,
        include_deleted: bool = False,
    ) -> dict[str, Any]:
        """Update a row; OCC when ``expected_version`` is supplied."""
        s = self._schema
        row = self._prepare(changes, partial=True)
        if s.primary_key in row and row[s.primary_key] != pk:
            raise DataValidationError(
                "primary key cannot be changed via update",
                context={"table": s.name, "column": s.primary_key},
            )
        if not row:
            return self.get_or_raise(
                pk, include_deleted=include_deleted
            )
        sets = [f"{c} = ?" for c in row]
        params: list[Any] = [row[c] for c in row]
        where = [
            f"{s.primary_key} = ?",
            self._ns_clause(),
            self._live_clause(include_deleted=include_deleted),
        ]
        wparams: list[Any] = [pk, self._ns]
        if s.version_column:
            current = expected_version
            if current is None:
                existing = self.get(pk, include_deleted=include_deleted)
                if existing is None:
                    raise RowNotFound(
                        f"row {pk!r} not found for update",
                        context={"table": s.name, "pk": repr(pk)},
                    )
                current = int(existing[s.version_column])
            sets.append(f"{s.version_column} = {s.version_column} + 1")
            where.append(f"{s.version_column} = ?")
            wparams.append(current)
        sql = (
            f"UPDATE {s.name} SET {', '.join(sets)} "
            f"WHERE {' AND '.join(where)}"
        )
        cur = self._exec(sql, params + wparams, table=s.name)
        if cur.rowcount == 0:
            # Distinguish "missing" from "version conflict".
            if s.version_column and expected_version is not None:
                current_row = self.get(pk, include_deleted=True)
                if current_row is not None:
                    raise DataConflictError(
                        f"version conflict on {pk!r}: expected "
                        f"{expected_version}, found "
                        f"{current_row[s.version_column]}",
                        context={
                            "table": s.name,
                            "pk": repr(pk),
                            "expected_version": expected_version,
                            "actual_version": current_row[s.version_column],
                        },
                    )
            raise RowNotFound(
                f"row {pk!r} not found for update",
                context={"table": s.name, "pk": repr(pk)},
            )
        return self.get_or_raise(pk, include_deleted=include_deleted)

    def delete(
        self, pk: Any, *, force: bool = False, expected_version: int | None = None
    ) -> bool:
        """Delete a row — soft by default when a tombstone column exists."""
        s = self._schema
        if s.soft_delete_column and not force:
            sql = (
                f"UPDATE {s.name} SET {s.soft_delete_column} = 1 "
                f"WHERE {s.primary_key} = ? AND {self._ns_clause()} "
                f"AND {s.soft_delete_column} IS NULL"
            )
            params: list[Any] = [pk, self._ns]
            if s.version_column and expected_version is not None:
                sql += f" AND {s.version_column} = ?"
                params.append(expected_version)
            cur = self._exec(sql, params, table=s.name)
            return cur.rowcount > 0
        sql = (
            f"DELETE FROM {s.name} WHERE {s.primary_key} = ? "
            f"AND {self._ns_clause()}"
        )
        cur = self._exec(sql, [pk, self._ns], table=s.name)
        return cur.rowcount > 0

    def restore(self, pk: Any) -> bool:
        """Undo a soft delete."""
        s = self._schema
        if not s.soft_delete_column:
            raise DataValidationError(
                "table has no soft-delete column",
                context={"table": s.name},
            )
        sql = (
            f"UPDATE {s.name} SET {s.soft_delete_column} = NULL "
            f"WHERE {s.primary_key} = ? AND {self._ns_clause()} "
            f"AND {s.soft_delete_column} IS NOT NULL"
        )
        cur = self._exec(sql, [pk, self._ns], table=s.name)
        return cur.rowcount > 0

    # -- reads ------------------------------------------------------------
    def count(
        self,
        filters: Sequence[FilterSpec] = (),
        *,
        include_deleted: bool = False,
    ) -> int:
        s = self._schema
        where, values = self._filter_sql(filters)
        sql = (
            f"SELECT COUNT(*) AS n FROM {s.name} "
            f"WHERE {self._ns_clause()} AND "
            f"{self._live_clause(include_deleted=include_deleted)}"
        )
        if where:
            sql += f" AND ({where})"
        rows = self._engine.query(sql, [self._ns, *values])
        return int(rows[0]["n"])

    def list(
        self,
        *,
        filters: Sequence[FilterSpec] = (),
        sorts: Sequence[SortSpec] = (),
        limit: int | None = None,
        offset: int = 0,
        include_deleted: bool = False,
    ) -> list[dict[str, Any]]:
        s = self._schema
        where, values = self._filter_sql(filters)
        sql = (
            f"SELECT * FROM {s.name} WHERE {self._ns_clause()} AND "
            f"{self._live_clause(include_deleted=include_deleted)}"
        )
        params: list[Any] = [self._ns]
        if where:
            sql += f" AND ({where})"
            params.extend(values)
        sql += self._order_sql(sorts, default=s.primary_key)
        if limit is not None:
            if not isinstance(limit, int) or limit < 1:
                raise DataValidationError(
                    "limit must be a positive integer",
                    context={"limit": repr(limit)},
                )
            if self._limits is not None:
                self._limits.check_page_size(limit)
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        rows = self._engine.query(sql, params)
        return rows

    def page(
        self,
        page: PageRequest | None = None,
        *,
        filters: Sequence[FilterSpec] = (),
        sorts: Sequence[SortSpec] = (),
        include_deleted: bool = False,
    ) -> PageResult:
        page = page or PageRequest()
        if self._limits is not None:
            self._limits.check_page_size(page.limit)
        total = self.count(filters, include_deleted=include_deleted)
        items = self.list(
            filters=filters,
            sorts=sorts,
            limit=page.limit,
            offset=page.offset,
            include_deleted=include_deleted,
        )
        return PageResult(
            items=tuple(items),
            total=total,
            limit=page.limit,
            offset=page.offset,
        )

    # -- bulk update ------------------------------------------------------
    def update_many(
        self,
        filters: Sequence[FilterSpec],
        changes: Mapping[str, Any],
    ) -> int:
        """Update all rows in THIS namespace matching the filters."""
        s = self._schema
        row = self._prepare(changes, partial=True)
        if not row:
            raise DataValidationError(
                "update_many requires at least one column to change"
            )
        sets = [f"{c} = ?" for c in row]
        params: list[Any] = [row[c] for c in row]
        where, fvalues = self._filter_sql(filters)
        sql = (
            f"UPDATE {s.name} SET {', '.join(sets)} "
            f"WHERE {self._ns_clause()} AND "
            f"{self._live_clause(include_deleted=False)}"
        )
        wparams: list[Any] = [self._ns]
        if where:
            sql += f" AND ({where})"
            wparams.extend(fvalues)
        cur = self._exec(sql, params + wparams, table=s.name)
        return cur.rowcount


def s_name(schema: TableSchema) -> str:
    return schema.name
