"""Shared value objects for the data infrastructure layer.

Small, immutable (frozen) types used across components: identifiers,
namespaces, page requests/results, sort/filter specs, and the schema
descriptors that drive both the repository layer and migrations.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from .errors import DataValidationError, NamespaceError

__all__ = [
    "NAMESPACE_RE",
    "TABLE_RE",
    "COLUMN_RE",
    "validate_namespace",
    "validate_identifier",
    "PageRequest",
    "PageResult",
    "SortSpec",
    "FilterOp",
    "FilterSpec",
    "ColumnDef",
    "TableSchema",
    "IndexDef",
]

#: Namespace shape: dotted lowercase, e.g. ``finance``, ``ai.intelligence``.
NAMESPACE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$")
TABLE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
COLUMN_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_MAX_NAMESPACE_LEN = 128


def validate_namespace(ns: str) -> str:
    """Validate and return an isolation namespace.

    Namespaces are the primary isolation boundary — every repository
    row, cache entry and vector record is scoped by one.
    """
    if not isinstance(ns, str) or not ns:
        raise NamespaceError(
            "namespace must be a non-empty string",
            context={"namespace": repr(ns)},
        )
    if len(ns) > _MAX_NAMESPACE_LEN:
        raise NamespaceError(
            f"namespace longer than {_MAX_NAMESPACE_LEN} chars",
            context={"namespace": ns[:32] + "…", "length": len(ns)},
        )
    if not NAMESPACE_RE.match(ns):
        raise NamespaceError(
            "namespace must be dotted lowercase "
            "(e.g. 'finance' or 'finance.instruments')",
            context={"namespace": ns[:64]},
        )
    return ns


def validate_identifier(name: str, *, kind: str) -> str:
    """Validate a table/column identifier (SQL-injection surface)."""
    if not isinstance(name, str) or not name:
        raise DataValidationError(
            f"{kind} must be a non-empty string",
            context={"kind": kind, "value": repr(name)},
        )
    pattern = TABLE_RE if kind == "table" else COLUMN_RE
    if not pattern.match(name):
        raise DataValidationError(
            f"invalid {kind} identifier {name!r} "
            "(expected lowercase snake_case)",
            context={"kind": kind, "value": name[:64]},
        )
    return name


# -- pagination ------------------------------------------------------------
@dataclass(frozen=True)
class PageRequest:
    """Bounds-checked pagination input."""

    limit: int = 50
    offset: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.limit, int) or self.limit < 1:
            raise DataValidationError(
                "page limit must be a positive integer",
                context={"limit": repr(self.limit)},
            )
        if self.limit > 10_000:
            raise DataValidationError(
                "page limit exceeds maximum (10000)",
                context={"limit": self.limit},
            )
        if not isinstance(self.offset, int) or self.offset < 0:
            raise DataValidationError(
                "page offset must be a non-negative integer",
                context={"offset": repr(self.offset)},
            )


@dataclass(frozen=True)
class PageResult:
    """One page of rows plus the total count for the same filter."""

    items: tuple[Any, ...]
    total: int
    limit: int
    offset: int

    @property
    def has_more(self) -> bool:
        return self.offset + len(self.items) < self.total

    @property
    def pages(self) -> int:
        if self.total <= 0:
            return 0
        return (self.total + self.limit - 1) // self.limit


# -- filtering & sorting ---------------------------------------------------
class FilterOp(str):
    """Allowed filter operators (closed set — no raw SQL)."""

    EQ = "eq"
    NE = "ne"
    LT = "lt"
    LTE = "lte"
    GT = "gt"
    GTE = "gte"
    IN = "in"
    LIKE = "like"
    IS_NULL = "is_null"
    NOT_NULL = "not_null"


_ALLOWED_OPS = frozenset(
    {
        FilterOp.EQ,
        FilterOp.NE,
        FilterOp.LT,
        FilterOp.LTE,
        FilterOp.GT,
        FilterOp.GTE,
        FilterOp.IN,
        FilterOp.LIKE,
        FilterOp.IS_NULL,
        FilterOp.NOT_NULL,
    }
)


@dataclass(frozen=True)
class FilterSpec:
    """A single parameterised predicate — column must be whitelisted."""

    column: str
    op: str = FilterOp.EQ
    value: Any = None

    def __post_init__(self) -> None:
        validate_identifier(self.column, kind="column")
        if self.op not in _ALLOWED_OPS:
            raise DataValidationError(
                f"unsupported filter operator {self.op!r}",
                context={"column": self.column, "op": repr(self.op)},
            )
        if self.op in (FilterOp.IN,):
            if not isinstance(self.value, (list, tuple, set, frozenset)):
                raise DataValidationError(
                    "filter 'in' requires a sequence value",
                    context={"column": self.column},
                )
        if self.op in (FilterOp.IS_NULL, FilterOp.NOT_NULL):
            object.__setattr__(self, "value", None)


@dataclass(frozen=True)
class SortSpec:
    """Sort by a whitelisted column."""

    column: str
    descending: bool = False

    def __post_init__(self) -> None:
        validate_identifier(self.column, kind="column")


# -- schema descriptors ----------------------------------------------------
@dataclass(frozen=True)
class ColumnDef:
    """One column of a logical table.

    ``sql_type`` is drawn from a closed set mapped per backend — the
    repository never interpolates user data into DDL.
    """

    name: str
    sql_type: str = "TEXT"          # TEXT | INTEGER | REAL | BLOB
    nullable: bool = True
    primary_key: bool = False
    unique: bool = False
    default: Any = None
    # Referential integrity (foreign key to another table's pk).
    references: tuple[str, str] | None = None  # (table, column)
    check: str | None = None        # backend-validated CHECK fragment

    _ALLOWED_SQL_TYPES = frozenset({"TEXT", "INTEGER", "REAL", "BLOB"})

    def __post_init__(self) -> None:
        validate_identifier(self.name, kind="column")
        if self.sql_type.upper() not in self._ALLOWED_SQL_TYPES:
            raise DataValidationError(
                f"unsupported sql_type {self.sql_type!r} for column "
                f"{self.name!r}",
                context={
                    "column": self.name,
                    "allowed": sorted(self._ALLOWED_SQL_TYPES),
                },
            )
        object.__setattr__(self, "sql_type", self.sql_type.upper())
        if self.primary_key:
            object.__setattr__(self, "nullable", False)
        if self.references is not None:
            tbl, col = self.references
            validate_identifier(tbl, kind="table")
            validate_identifier(col, kind="column")


@dataclass(frozen=True)
class IndexDef:
    """A secondary index over whitelisted columns."""

    columns: tuple[str, ...]
    unique: bool = False
    name: str = ""

    def __post_init__(self) -> None:
        if not self.columns:
            raise DataValidationError("index requires at least one column")
        for c in self.columns:
            validate_identifier(c, kind="column")
        if not self.name:
            object.__setattr__(
                self, "name", "ix_" + "_".join(self.columns)
            )
        else:
            validate_identifier(self.name, kind="table")


@dataclass(frozen=True)
class TableSchema:
    """Logical table: columns, indexes, namespace + soft-delete policy."""

    name: str
    columns: tuple[ColumnDef, ...]
    indexes: tuple[IndexDef, ...] = ()
    #: Namespace isolation column — every row carries its namespace.
    namespace_column: str | None = "namespace"
    #: Soft-delete tombstone column (None => hard delete only).
    soft_delete_column: str | None = None
    #: Optimistic-concurrency version column (None => no OCC).
    version_column: str | None = None

    def __post_init__(self) -> None:
        validate_identifier(self.name, kind="table")
        if not self.columns:
            raise DataValidationError(
                "table schema requires at least one column",
                context={"table": self.name},
            )
        names = [c.name for c in self.columns]
        if len(names) != len(set(names)):
            dupes = sorted({n for n in names if names.count(n) > 1})
            raise DataValidationError(
                "duplicate column names",
                context={"table": self.name, "duplicates": dupes},
            )
        pks = [c for c in self.columns if c.primary_key]
        if len(pks) != 1:
            raise DataValidationError(
                "table schema requires exactly one primary key column",
                context={"table": self.name, "primary_keys": len(pks)},
            )
        for special in (
            self.namespace_column,
            self.soft_delete_column,
            self.version_column,
        ):
            if special is not None and special not in names:
                raise DataValidationError(
                    f"special column {special!r} not defined in columns",
                    context={"table": self.name, "column": special},
                )

    # -- helpers ----------------------------------------------------------
    @property
    def primary_key(self) -> str:
        return next(c.name for c in self.columns if c.primary_key)

    @property
    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    def column(self, name: str) -> ColumnDef:
        for c in self.columns:
            if c.name == name:
                return c
        raise DataValidationError(
            f"unknown column {name!r} on table {self.name!r}",
            context={"table": self.name, "column": name},
        )

    def has_column(self, name: str) -> bool:
        return name in self.column_names

    @classmethod
    def from_dict(cls, spec: Mapping[str, Any]) -> "TableSchema":
        """Build from a plain mapping (config/registry friendly)."""
        cols = []
        for raw in spec.get("columns", ()):
            if isinstance(raw, ColumnDef):
                cols.append(raw)
                continue
            c = dict(raw)
            refs = c.pop("references", None)
            cols.append(
                ColumnDef(
                    references=tuple(refs) if refs else None, **c
                )
            )
        idxs = []
        for raw in spec.get("indexes", ()):
            if isinstance(raw, IndexDef):
                idxs.append(raw)
                continue
            i = dict(raw)
            if "columns" in i:
                i["columns"] = tuple(i["columns"])
            idxs.append(IndexDef(**i))
        return cls(
            name=spec["name"],
            columns=tuple(cols),
            indexes=tuple(idxs),
            namespace_column=spec.get("namespace_column", "namespace"),
            soft_delete_column=spec.get("soft_delete_column"),
            version_column=spec.get("version_column"),
        )
