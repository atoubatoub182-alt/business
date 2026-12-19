# Repository Guide

`omar_data.repository` — business data access without hand-written SQL.

## Creating repositories

```python
from omar_data import ColumnDef, TableSchema, IndexDef

schema = TableSchema(
    name="accounts",
    columns=(
        ColumnDef("id", "TEXT", primary_key=True),
        ColumnDef("namespace", "TEXT", nullable=False),
        ColumnDef("name", "TEXT", nullable=False),
        ColumnDef("balance", "TEXT"),
        ColumnDef("version", "INTEGER", nullable=False, default=0),
        ColumnDef("deleted_at", "INTEGER"),
    ),
    soft_delete_column="deleted_at",
    version_column="version",
)

repos = engine.get_service("data.repository")
repo = repos.create(schema, namespace="finance")   # applies DDL (idempotent)
```

`RepositoryFactory.create` registers the schema and creates the table
if needed — the repository is usable immediately. The `namespace` is
stamped into every row and every query.

## CRUD

| Method | Behavior |
|---|---|
| `insert(data)` | validates, stamps namespace, returns the stored row |
| `insert_many(rows)` | one transaction — all rows or none (limits enforced first) |
| `get(pk)` | row dict or `None` (soft-deleted hidden by default) |
| `get_or_raise(pk)` | `RowNotFound` with table/pk context |
| `exists(pk)` | bool |
| `update(pk, changes)` | OCC via `version` column; **rejects primary-key change**; `RowNotFound` if missing |
| `update_many(filter, changes)` | atomic bulk update |
| `delete(pk, force=False)` | soft delete (tombstone) unless `force=True` |
| `restore(pk)` | clears the tombstone |
| `count(filters=...)` / `list(filters=..., sorts=..., limit=..., offset=...)` | filtered reads |
| `page(PageRequest(...), filters=..., sorts=...)` | `PageResult(items, total, limit, offset, has_more)` — bounded page size |

## Filtering & ordering

```python
from omar_data import FilterSpec, PageRequest, SortSpec

repo.list(
    filters=(FilterSpec("active", "eq", 1),
             FilterSpec("balance", "gte", "100")),
    sorts=(SortSpec("name"), SortSpec("balance", descending=True)),
    limit=50,
)
```

- columns are validated against the schema (unknown column →
  `DataValidationError` with `context["unknown"]`);
- values are bound as parameters — never interpolated;
- `PageRequest(limit=..., offset=...)` enforces
  `ResourceLimits.max_page_size` (`DataLimitError` beyond it).

## Optimistic concurrency (OCC)

Tables with a `version` column get compare-and-swap updates:

```python
row = repo.get("a1")
repo.update("a1", {"name": "new"}, expected_version=row["version"])
# concurrent writer won → DataConflictError (code CONFLICT)
```

## Soft delete

With `soft_delete_column`, `delete()` writes a tombstone; reads hide
the row; `restore()` brings it back; `delete(force=True)` removes it.
Cross-namespace `update/delete` are no-ops / `RowNotFound` — the
namespace clause is in every statement (isolation, not obscurity).

## Limits

The factory passes the module's `ResourceLimits`: page size, rows per
statement and blob size are enforced *before* execution
(`DataLimitError`), so a runaway query never reaches SQLite.

## Evidence

`tests/test_data_repository.py` (37 tests): CRUD, bulk atomicity,
pagination, filters, OCC conflicts, soft delete, injection attempts.
