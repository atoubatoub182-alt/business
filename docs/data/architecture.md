# Data Architecture

## Package layout

```
omar_data/
├── errors.py        # DataError hierarchy (typed codes for every failure)
├── types.py         # ColumnDef, TableSchema, FilterSpec, PageRequest, …
├── database.py      # DatabaseEngine interface + SqliteEngine (+ PostgresEngine stub)
├── repository.py    # Repository (typed CRUD) + RepositoryFactory
├── schema.py        # SchemaRegistry, DDL generation, DriftReport
├── migrations.py    # Migration, MigrationRegistry, MigrationRunner
├── storage.py       # FileStorageEngine (atomic, checksummed, quotas)
├── cache.py         # DataCache (unified interface over the AI cache)
├── vectors.py       # SqliteVectorStore + VectorRecord/VectorMatch
├── versioning.py    # ProvenanceStore (versions, lineage, audit events)
├── integrity.py     # Money, RecordValidator, QuarantineStore
├── backup.py        # BackupManager (backup/verify/restore/retention)
├── security.py      # namespaces, classification, redaction, limits, temps
├── observability.py # DataMonitor (metrics, logs, correlation ids)
├── module.py        # DataInfrastructureModule (Phase 1.1 integration)
└── __init__.py      # public API, __version__ = "1.3.0"
```

## Module wiring

`DataInfrastructureModule` (id `data.infrastructure`) is a normal
Phase 1.1 module:

- hooks `initialize / activate / suspend / resume / shutdown / health`;
- builds its components in `initialize`, registers **12 services**
  through `ModuleContext.register(...)` (owner forced to the module):
  `data.database`, `data.schema`, `data.migrations`, `data.storage`,
  `data.cache`, `data.vectors`, `data.repository`, `data.provenance`,
  `data.backup`, `data.integrity`, `data.monitor`, `data.limits`;
- declares `events` (optional) and other core services as
  `DependencySpec`s; failures are contained — a broken database path
  marks the module FAILED while the engine keeps running DEGRADED;
- holds **no global state**: every engine instance gets its own
  module instance, connections, storage root and cache wiring.

```
CoreEngine
 ├── ai.intelligence  (Phase 1.2, optional)
 │     └── ai.cache ────────────────┐  (shared ResponseCache)
 └── data.infrastructure (Phase 1.3)│
       ├── data.database  → SqliteEngine (WAL, FK, busy-retry)
       ├── data.cache     → DataCache ──┘  wraps ai.cache when present,
       │                                  else MemoryCacheBackend (same class)
       ├── data.storage   → FileStorageEngine (root + quotas)
       ├── data.vectors   → SqliteVectorStore (tables in the same DB)
       ├── data.repository→ RepositoryFactory (namespace-bound repos)
       ├── data.provenance→ ProvenanceStore (versions + audit)
       ├── data.backup    → BackupManager
       └── data.integrity → QuarantineStore / RecordValidator
```

## Configuration

All config lives under `modules["data.infrastructure"]`:

| Key | Default | Meaning |
|---|---|---|
| `database.path` | `data/omar-data.sqlite3` | SQLite file (`:memory:` allowed) |
| `database.timeout` / `busy_timeout_ms` | 5.0 / 5000 | lock waits |
| `database.wal` / `foreign_keys` | true / true | pragmas |
| `storage.root` | `data/storage` | file storage root |
| `storage.quota_bytes` | from `limits.max_storage_bytes` | global quota |
| `storage.fsync` | true | durable atomic writes |
| `cache.max_entries` / `default_ttl_seconds` | backend policy | cache sizing |
| `limits.*` | see [Security](security.md) | page/blob/row/dimension caps |
| `backup.dir` / `keep` | `data/backups` / 10 | backup workspace + retention |
| `auto_migrate` | true | run pending migrations at init |

## Design rules

1. **No duplicate storage or cache.** File storage is the one local
   file store; the cache is always `omar_ai.cache.ResponseCache`
   behind the `DataCache` interface (see [cache.md](cache.md)).
2. **Interfaces first, local backend second.** `DatabaseEngine` and
   `CacheBackend` are abstract; `PostgresEngine` / `RedisCacheBackend`
   exist as *declared, unavailable* stubs — they raise, they never
   pretend to work.
3. **Namespaces are the isolation boundary** — every row, cache key,
   vector record and file carries one (see [security.md](security.md)).
4. **Everything is typed on failure**: `DataIntegrityError`,
   `DataConnectionError`, `DataLimitError`, `QuotaExceededError`,
   `MigrationError`, `StorageError`, … with stable `code` fields.
5. **Financial math uses `Money`/Decimal** — floats are rejected for
   precise values (`omar_data.integrity.Money`); quality intake and
   quarantine live in `RecordValidator` / `QuarantineStore`.
