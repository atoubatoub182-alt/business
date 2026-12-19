"""Schema management: DDL generation, drift detection, compatibility.

A :class:`TableSchema` (see :mod:`omar_data.types`) is the single
source of truth. This module turns it into backend DDL, detects drift
between declared schema and the live database, and validates rows.

New module schemas plug in by registering their own
:class:`TableSchema` + migrations — the engine core never changes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

from .database import DatabaseEngine
from .errors import DataValidationError, SchemaError
from .types import ColumnDef, TableSchema, validate_identifier

__all__ = [
    "SchemaRegistry",
    "DDL",
    "DriftReport",
    "validate_row",
    "json_safe",
]

_JSON_TYPES = (dict, list, tuple, str, int, float, bool, type(None))


def json_safe(value: Any) -> Any:
    """Coerce a value into something ``json.dumps`` accepts (for metadata)."""
    if isinstance(value, _JSON_TYPES):
        return value
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, (set, frozenset)):
        return sorted(json_safe(v) for v in value)
    if isinstance(value, Mapping):
        return {str(k): json_safe(v) for k, v in value.items()}
    return str(value)


def validate_row(schema: TableSchema, row: Mapping[str, Any]) -> dict[str, Any]:
    """Type-check + coerce one row against the schema.

    Raises :class:`DataValidationError` on unknown columns, wrong types
    or missing required (non-nullable, no-default) values.
    """
    known = set(schema.column_names)
    unknown = sorted(set(row) - known)
    if unknown:
        raise DataValidationError(
            f"unknown column(s) for table {schema.name!r}",
            context={"table": schema.name, "unknown": unknown},
        )
    out: dict[str, Any] = {}
    for col in schema.columns:
        if col.name in row:
            value = row[col.name]
        elif col.default is not None:
            value = col.default
        elif col.primary_key or col.nullable:
            continue
        else:
            raise DataValidationError(
                f"required column {col.name!r} missing",
                context={"table": schema.name, "column": col.name},
            )
        out[col.name] = _coerce_column(col, value, table=schema.name)
    return out


def _coerce_column(col: ColumnDef, value: Any, *, table: str) -> Any:
    if value is None:
        if not col.nullable and not col.primary_key:
            raise DataValidationError(
                f"column {col.name!r} may not be NULL",
                context={"table": table, "column": col.name},
            )
        return None
    t = col.sql_type
    if t == "INTEGER":
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int):
            return value
        raise DataValidationError(
            f"column {col.name!r} requires INTEGER",
            context={"table": table, "column": col.name,
                     "got": type(value).__name__},
        )
    if t == "REAL":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise DataValidationError(
                f"column {col.name!r} requires REAL",
                context={"table": table, "column": col.name,
                         "got": type(value).__name__},
            )
        return float(value)
    if t == "BLOB":
        if not isinstance(value, (bytes, bytearray, memoryview)):
            raise DataValidationError(
                f"column {col.name!r} requires BLOB",
                context={"table": table, "column": col.name,
                         "got": type(value).__name__},
            )
        return bytes(value)
    if not isinstance(value, str):
        raise DataValidationError(
            f"column {col.name!r} requires TEXT",
            context={"table": table, "column": col.name,
                     "got": type(value).__name__},
        )
    return value


# ---------------------------------------------------------------------------
# DDL
# ---------------------------------------------------------------------------
class DDL:
    """Static DDL builder for the SQLite backend."""

    @staticmethod
    def create_table(schema: TableSchema, *, if_not_exists: bool = True) -> str:
        s = "IF NOT EXISTS " if if_not_exists else ""
        # Namespace-isolated tables get a COMPOSITE primary key
        # (namespace, id): the same logical id may exist in different
        # namespaces, while remaining unique within one.
        ns = schema.namespace_column
        pk = schema.primary_key
        composite = ns is not None and ns != pk
        lines: list[str] = []
        for c in schema.columns:
            line = f'"{c.name}" {c.sql_type}'
            if c.primary_key and not composite:
                line += " PRIMARY KEY"
                if c.sql_type == "INTEGER":
                    line += " AUTOINCREMENT"
            elif c.primary_key and composite:
                line += " NOT NULL"  # part of table-level PK below
            if not c.nullable and not c.primary_key:
                line += " NOT NULL"
            if c.unique and not c.primary_key:
                line += " UNIQUE"
            if c.default is not None:
                line += f" DEFAULT {_sql_literal(c.default)}"
            if c.references:
                ref_tbl, ref_col = c.references
                line += (
                    f' REFERENCES "{ref_tbl}" ("{ref_col}")'
                    f" ON DELETE CASCADE"
                )
            lines.append(f"    {line}")
        if composite:
            lines.append(
                f'    PRIMARY KEY ("{ns}", "{pk}")'
            )
        body = ",\n".join(lines)
        return f'CREATE TABLE {s}"{schema.name}" (\n{body}\n)'

    @staticmethod
    def create_index(
        table: str, columns: Sequence[str], *, unique: bool = False,
        name: str = "", if_not_exists: bool = True,
    ) -> str:
        validate_identifier(table, kind="table")
        for c in columns:
            validate_identifier(c, kind="column")
        if not name:
            name = "ix_" + "_".join(columns)
        validate_identifier(name, kind="table")
        u = "UNIQUE " if unique else ""
        s = "IF NOT EXISTS " if if_not_exists else ""
        cols = ", ".join(f'"{c}"' for c in columns)
        return f'CREATE {u}INDEX {s}"{name}" ON "{table}" ({cols})'

    @staticmethod
    def drop_table(table: str) -> str:
        validate_identifier(table, kind="table")
        return f'DROP TABLE IF EXISTS "{table}"'


def _sql_literal(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        escaped = value.replace("'", "''")
        return f"'{escaped}'"
    if value is None:
        return "NULL"
    raise DataValidationError(
        "unsupported default literal",
        context={"type": type(value).__name__},
    )


# ---------------------------------------------------------------------------
# drift
# ---------------------------------------------------------------------------
@dataclass
class DriftReport:
    """Declared-vs-live differences."""

    missing_tables: list[str] = field(default_factory=list)
    extra_tables: list[str] = field(default_factory=list)
    missing_columns: dict[str, list[str]] = field(default_factory=dict)
    extra_columns: dict[str, list[str]] = field(default_factory=dict)
    type_mismatches: list[dict[str, str]] = field(default_factory=list)

    @property
    def has_drift(self) -> bool:
        return bool(
            self.missing_tables
            or self.extra_tables
            or self.missing_columns
            or self.extra_columns
            or self.type_mismatches
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "missing_tables": list(self.missing_tables),
            "extra_tables": list(self.extra_tables),
            "missing_columns": dict(self.missing_columns),
            "extra_columns": dict(self.extra_columns),
            "type_mismatches": list(self.type_mismatches),
            "has_drift": self.has_drift,
        }

    def raise_if_drift(self) -> None:
        if self.has_drift:
            raise SchemaError(
                "schema drift detected",
                code="SCHEMA_DRIFT",
                context=self.as_dict(),
            )


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------
class SchemaRegistry:
    """Registry of table schemas + DDL application + drift detection.

    Modules register their own schemas here; the data engine core
    stays untouched when new tables arrive.
    """

    def __init__(self, engine: DatabaseEngine, *, owner: str = "core") -> None:
        self._engine = engine
        self._owner = owner
        self._schemas: dict[str, TableSchema] = {}

    @property
    def owner(self) -> str:
        return self._owner

    def register(self, schema: TableSchema, *, replace: bool = False) -> None:
        if schema.name in self._schemas and not replace:
            raise SchemaError(
                f"table {schema.name!r} already registered",
                code="SCHEMA_DUPLICATE",
                context={"table": schema.name, "owner": self._owner},
            )
        self._schemas[schema.name] = schema

    def register_many(
        self, schemas: Iterable[TableSchema], *, replace: bool = False
    ) -> None:
        for s in schemas:
            self.register(s, replace=replace)

    def get(self, table: str) -> TableSchema:
        try:
            return self._schemas[table]
        except KeyError:
            raise SchemaError(
                f"table {table!r} not registered",
                code="SCHEMA_UNKNOWN",
                context={"table": table, "owner": self._owner},
            ) from None

    @property
    def tables(self) -> tuple[str, ...]:
        return tuple(sorted(self._schemas))

    def __contains__(self, table: object) -> bool:
        return table in self._schemas

    # -- DDL --------------------------------------------------------------
    def ddl_statements(self) -> list[str]:
        """All CREATE statements for registered tables + indexes."""
        stmts: list[str] = []
        for name in sorted(self._schemas):
            schema = self._schemas[name]
            stmts.append(DDL.create_table(schema))
            for idx in schema.indexes:
                stmts.append(
                    DDL.create_index(
                        schema.name,
                        idx.columns,
                        unique=idx.unique,
                        name=idx.name,
                    )
                )
        return stmts

    def apply(self) -> list[str]:
        """Create all registered tables/indexes (idempotent)."""
        applied: list[str] = []
        for stmt in self.ddl_statements():
            self._engine.execute(stmt)
            applied.append(stmt)
        return applied

    # -- introspection ----------------------------------------------------
    def live_tables(self) -> set[str]:
        rows = self._engine.query(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '_data_%'"
        )
        return {r["name"] for r in rows}

    def live_columns(self, table: str) -> dict[str, str]:
        validate_identifier(table, kind="table")
        rows = self._engine.query(f'PRAGMA table_info("{table}")')
        return {r["name"]: str(r["type"]).upper() for r in rows}

    # -- drift ------------------------------------------------------------
    def detect_drift(
        self, *, ignore_extra_tables: bool = False
    ) -> DriftReport:
        """Compare registered schemas against the live database."""
        report = DriftReport()
        live = self.live_tables()
        declared = set(self._schemas)
        report.missing_tables = sorted(declared - live)
        if not ignore_extra_tables:
            report.extra_tables = sorted(live - declared)
        for table in sorted(declared & live):
            live_cols = self.live_columns(table)
            schema = self._schemas[table]
            expected = {c.name: c.sql_type for c in schema.columns}
            missing = sorted(set(expected) - set(live_cols))
            if missing:
                report.missing_columns[table] = missing
            if not ignore_extra_tables:
                extra = sorted(set(live_cols) - set(expected))
                if extra:
                    report.extra_columns[table] = extra
            for col, exp_type in expected.items():
                actual = live_cols.get(col)
                if actual and actual != exp_type:
                    report.type_mismatches.append(
                        {
                            "table": table,
                            "column": col,
                            "expected": exp_type,
                            "actual": actual,
                        }
                    )
        return report

    def startup_check(self) -> DriftReport:
        """Startup compatibility: raise on missing tables/columns.

        Extra tables are tolerated (other modules may own them) but
        recorded — additive drift is reported, missing structure is
        fatal.
        """
        report = self.detect_drift(ignore_extra_tables=True)
        if report.missing_tables or report.missing_columns:
            raise SchemaError(
                "startup schema check failed: declared tables/columns "
                "missing from database (run migrations?)",
                code="SCHEMA_INCOMPATIBLE",
                context=report.as_dict(),
            )
        return report

    # -- row validation ---------------------------------------------------
    def validate(self, table: str, row: Mapping[str, Any]) -> dict[str, Any]:
        return validate_row(self.get(table), row)

    def snapshot(self) -> dict[str, Any]:
        """JSON-safe schema snapshot (for manifests/backup metadata)."""
        out: dict[str, Any] = {}
        for name, schema in sorted(self._schemas.items()):
            out[name] = {
                "columns": [
                    {
                        "name": c.name,
                        "sql_type": c.sql_type,
                        "nullable": c.nullable,
                        "primary_key": c.primary_key,
                        "unique": c.unique,
                        "default": json_safe(c.default),
                        "references": (
                            list(c.references) if c.references else None
                        ),
                    }
                    for c in schema.columns
                ],
                "indexes": [
                    {
                        "name": i.name,
                        "columns": list(i.columns),
                        "unique": i.unique,
                    }
                    for i in schema.indexes
                ],
                "namespace_column": schema.namespace_column,
                "soft_delete_column": schema.soft_delete_column,
                "version_column": schema.version_column,
            }
        return out

    def snapshot_json(self) -> str:
        return json.dumps(self.snapshot(), sort_keys=True)
