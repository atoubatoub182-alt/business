# Schema & Migrations

## Declaring tables

```python
from omar_data import ColumnDef, TableSchema, IndexDef, DDL

schema = TableSchema(
    name="instruments",
    columns=(
        ColumnDef("id", "TEXT", primary_key=True),
        ColumnDef("namespace", "TEXT", nullable=False),
        ColumnDef("symbol", "TEXT", nullable=False, unique=True),
        ColumnDef("price", "TEXT"),
        ColumnDef("version", "INTEGER", nullable=False, default=0),
    ),
    indexes=(IndexDef(("symbol",), unique=True),),
    soft_delete_column="deleted_at",   # column must be declared
    version_column="version",
)
print(DDL.create_table(schema))
```

Rules enforced in `TableSchema.__post_init__`:

- identifiers validated (`^[a-z][a-z0-9_]*$`-style, no injection);
- exactly one primary-key column;
- special columns (namespace/soft-delete/version) must exist;
- `namespace_column` defaults to `"namespace"` — set it to `None`
  only for genuinely global tables.

### Composite primary key

When a namespace column is present, DDL emits

```sql
PRIMARY KEY ("namespace", "id")
```

so the same logical id may exist in different namespaces while staying
unique inside one. Without a namespace column the classic single
column `PRIMARY KEY` is used.

## SchemaRegistry & drift

```python
reg = engine.get_service("data.schema")
reg.register(schema)      # or module.register_schema(schema)
reg.apply()               # CREATE TABLE/INDEX IF NOT EXISTS (idempotent)
report = reg.detect_drift()
report.has_drift          # bool
report.extra_columns       # {"accounts": ["rogue_col"]}
report.raise_if_drift()    # SchemaError(SCHEMA_DRIFT)
reg.startup_check()        # fatal on MISSING tables/columns,
                           # additive drift tolerated + recorded
```

- **drift detection** compares declared schema vs live `sqlite_master`
  / `PRAGMA table_info` — catches columns added or removed outside
  the registry;
- **startup compatibility**: missing structure raises
  `SchemaError(SCHEMA_INCOMPATIBLE)`; extra tables are tolerated
  (other modules may own them);
- future modules add their own tables via
  `module.register_schema(...)` — the core engine never changes.

## Migrations

```python
from omar_data import Migration, MigrationRunner, MigrationRegistry

reg = MigrationRegistry()
reg.add(Migration(
    1, "add_balance_index",
    up=lambda eng: eng.execute("CREATE INDEX ix_bal ON accounts(balance)"),
    down=lambda eng: eng.execute("DROP INDEX ix_bal"),
    description="index for balance queries",
))
runner = MigrationRunner(engine, reg)   # history table _data_migrations
runner.migrate()                        # ordered, atomic per step
runner.applied_versions()               # {1}
runner.pending()                        # []
runner.rollback(to_version=0)           # requires down()
runner.validate_history()               # checksum/conflict detection
```

Guarantees (each tested):

| Guarantee | Mechanism |
|---|---|
| ordered execution | versions ascend; dependencies must be lower (`MIGRATION_CYCLE` if not) |
| atomic step | migration body + history row share one transaction — failure rolls back both (`MIGRATION_FAILED`), nothing partial persists |
| re-run safe | applied versions are skipped; `migrate()` is idempotent |
| tamper detection | history stores a checksum over version/id/depends/description — editing an applied migration → `MIGRATION_CHECKSUM_MISMATCH` |
| missing migration | history row without registry entry → `MIGRATION_MISSING` |
| no data loss | failed migration leaves prior data and schema untouched |

Checksums cover identity + ordering metadata (documented contract);
change the *body* freely, but never the identity of an applied step
without a new version.

## Module integration

`DataInfrastructureModule` runs `core_schemas()` DDL and, with
`auto_migrate: true` (default), applies migrations registered through
`module.register_migrations(*Migration)` **before engine start**.

## Evidence

`tests/test_data_schema.py` (31 tests) and
`tests/test_data_migrations.py` (25 tests): fresh DB, partial
upgrade, mid-migration failure, retry, tamper, missing/conflicting
registrations, rollback.
