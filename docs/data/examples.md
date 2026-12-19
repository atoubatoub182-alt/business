# Integration Examples

The canonical, **verified-runnable** example lives at
[`examples.py`](examples.py) in this directory:

```bash
python3 docs/data/examples.py
# … step-by-step transcript …
# ALL EXAMPLES OK
```

It exercises, end to end against a real engine: module startup,
schema + repository CRUD with OCC, transactions with savepoints,
migrations, file storage, cache namespace isolation, vector search,
versioning + provenance, `Money` float rejection, backup → verify →
restore into an isolated target, health + clean shutdown. Every
snippet below is extracted from that script.

## 1. Boot the data layer

```python
from omar_core import CoreEngine
from omar_data import DataInfrastructureModule

engine = CoreEngine({
    "modules": {"data.infrastructure": {
        "database": {"path": "example.sqlite3"},
        "storage": {"root": "storage"},
        "backup": {"dir": "backups"},
    }}
})
engine.register_module(DataInfrastructureModule())
report = engine.start()          # HealthReport — .status, not .overall
print(report.status)             # HealthStatus.OK
```

## 2. Schema, repository, optimistic concurrency

```python
from omar_data import (ColumnDef, TableSchema, IndexDef,
                       DataConflictError, FilterSpec, PageRequest)

accounts = TableSchema(
    name="accounts",
    columns=(
        ColumnDef("id", "TEXT", primary_key=True),
        ColumnDef("namespace", "TEXT", nullable=False),
        ColumnDef("name", "TEXT", nullable=False),
        ColumnDef("balance", "TEXT"),
        ColumnDef("active", "INTEGER"),
        ColumnDef("version", "INTEGER", nullable=False, default=0),
        ColumnDef("deleted_at", "INTEGER"),
    ),
    indexes=(IndexDef(("name",)),),
    soft_delete_column="deleted_at",
    version_column="version",
)

repos = engine.get_service("data.repository")
repo = repos.create(accounts, namespace="finance")   # DDL applied
row = repo.insert({"id": "acc-1", "name": "Operating",
                   "balance": "1000.00"})
repo.update("acc-1", {"balance": "1250.50"},
            expected_version=row["version"])         # bumps to 1
# stale writer → DataConflictError
page = repo.page(PageRequest(limit=5))
print(len(page.items), "of", page.total)
```

## 3. Transactions with savepoints

```python
db = engine.get_service("data.database")
with db.transaction():
    db.execute("UPDATE accounts SET name = ? WHERE id = ?",
               ("Operating v2", "acc-1"))
    try:
        with db.transaction():            # nested → SAVEPOINT
            db.execute("UPDATE accounts SET name = 'boom' "
                       "WHERE id = 'missing-id'")
            raise RuntimeError("inner failure")
    except RuntimeError:
        pass                              # savepoint rolled back
# outer data intact: "Operating v2"
```

## 4. Migrations

```python
from omar_data import Migration, MigrationRegistry, MigrationRunner

reg = MigrationRegistry()
reg.add(Migration(1, "accounts_tag",
                  up=lambda e: e.execute(
                      "ALTER TABLE accounts ADD COLUMN tag TEXT "
                      "DEFAULT 'none'"),
                  description="add tag column"))
runner = MigrationRunner(db, reg)
runner.migrate()                # atomic per step; re-run is a no-op
runner.pending()                # []
```

## 5. Storage, cache, vectors

```python
storage = engine.get_service("data.storage")
storage.put("finance", "report-2026", b"quarterly numbers")
assert storage.verify("finance") == []          # checksums clean

cache = engine.get_service("data.cache")
cache.put("fx-rate", {"eurusd": 1.09},
          namespace="finance", ttl_seconds=60)
assert cache.get("fx-rate", namespace="ops") is None   # isolation

from omar_data import VectorRecord
vectors = engine.get_service("data.vectors")
vectors.upsert(VectorRecord(id="doc-1", namespace="research",
                            vector=(1.0, 0.0, 0.0),
                            model="provided-by-caller"))
hits = vectors.search((1.0, 0.1, 0.0), namespace="research", k=2)
print(hits[0].record.id, round(hits[0].score, 4))
```

> Embeddings are **never invented**: vectors come from the caller
> (a real provider's output). No embedding provider is connected in
> this environment — see [vectors.md](vectors.md).

## 6. Versioning, provenance, audit

```python
prov = engine.get_service("data.provenance")
prov.record("accounts", "acc-1", {"balance": "1250.50"},
            namespace="finance", source="ledger-import",
            actor="importer",
            occurred_at="2026-12-01T17:00:00+00:00")   # event time
prov.record("accounts", "acc-1", {"balance": "1300.00"},
            namespace="finance", source="manual-edit",
            actor="analyst")                            # v2
hist = prov.history("accounts", "acc-1", namespace="finance")
# [v2, v1] — recorded_at (ingestion) != occurred_at (event)
prov.lineage("accounts", "acc-1", namespace="finance")  # hash-verified
prov.audit("analysis.run", namespace="finance",
           entity_type="report", entity_id="pnl-12",
           actor="analyst-1", details={"rows": 1820})
```

## 7. Money — no floats for precise values

```python
from omar_data import Money
Money("10.50")          # ok
Money(10.5)             # DataValidationError — float rejected
```

## 8. Backup → verify → restore (isolated)

```python
backup = engine.get_service("data.backup")
info = backup.backup_database()
assert backup.verify_backup(info) == []        # checksums + PRAGMA
result = backup.restore_database(
    info, target_path="restored.sqlite3")      # NEW file only
assert result["verified"] and result["restored"]
```

The live database is never touched by restore — see
[backup-recovery.md](backup-recovery.md).

## 9. Shutdown

```python
print(engine.health().status)   # HealthStatus.OK
engine.stop()
```
