# Data Infrastructure — Documentation (Phase 1.3)

The `omar_data` package: a real, local-first data layer built on
SQLite and the filesystem, integrated with Phase 1.1 CoreEngine and
reusing the Phase 1.2 AI Cache (no duplicate cache/storage systems).

## Guides

| # | Guide | Covers |
|---|-------|--------|
| 1 | [Data architecture](architecture.md) | Package layout, module wiring, service map, design rules |
| 2 | [Database engine](database-engine.md) | SQLite backend, connections, transactions, savepoints, errors |
| 3 | [Repository guide](repository.md) | Typed CRUD, bulk, pagination, filters, OCC, soft delete |
| 4 | [Schema & migrations](schema-migrations.md) | TableSchema, DDL, drift, migration registry & runner |
| 5 | [Storage engine](storage.md) | Atomic file storage, SHA-256, quotas, retention, verification |
| 6 | [Cache integration](cache.md) | Unified DataCache over the AI ResponseCache, namespaces, stampede |
| 7 | [Vector storage](vectors.md) | Local vector store, cosine/dot top-K, metadata filters, limits |
| 8 | [Data versioning](versioning.md) | Entity versions, history, lineage, snapshots, change detection |
| 9 | [Provenance](provenance.md) | Audit events, source attribution, event-vs-ingestion time |
| 10 | [Backup & recovery](backup-recovery.md) | Consistent backups, checksums, verified restore, retention |
| 11 | [Security](security.md) | Namespace isolation, classification, redaction, path safety, limits |
| 12 | [Performance](performance.md) | Measured numbers, environment, methodology |
| 13 | [Testing](testing.md) | 29 test groups, failure injection, how to run |
| 14 | [Integration examples](examples.md) | Runnable examples (verified to execute) |

## Quickstart

```python
from omar_data import DataInfrastructureModule
from omar_core import CoreEngine

engine = CoreEngine({"modules": {"data.infrastructure": {}}})
engine.register_module(DataInfrastructureModule())
engine.start()

repos = engine.get_service("data.repository")
# ... see the guides above
engine.stop()
```

## Honest-status summary

| Capability | Status |
|---|---|
| SQLite database engine (WAL, FK, savepoints) | **works locally**, tested |
| File storage (atomic, checksummed, quotas) | **works locally**, tested |
| Cache | **works** — reuses `omar_ai.cache.ResponseCache` (one implementation) |
| Vector store | **works locally** (SQLite tables, exact cosine/dot) |
| PostgreSQL backend | interface only — **not implemented, not tested** |
| Redis cache backend | interface only — construction **refuses** (no server/library) |
| Embedding creation | **not available** — no provider connected; vectors are accepted as input, never invented |

See the root [README](../../README.md) for the full platform picture.
