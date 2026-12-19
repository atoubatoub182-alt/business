# Database Engine

`omar_data.database` — the SQL execution layer.

## Interface

`DatabaseEngine` (abstract) exposes:

- `execute(sql, params)` / `executemany` / `query` / `query_one`
- `begin(immediate=False) -> TransactionHandle`
- `transaction()` — context-managed (commit on success, rollback on error)
- `close()`, `reopen()`, `health()`, `backup_to(dest)`
- properties: `path`, `backend_name`, `open_connection_count`, `closed`

**Parameterized queries only.** Non-sequence/mapping params (in
particular a bare `str`) are rejected by `_check_params` before the
statement runs — values never interpolate into SQL.

## SqliteEngine — the real local backend

- one connection **per thread** (thread-local), tracked for shutdown;
- pragmas on connect: `journal_mode=WAL` (file DBs),
  `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout`;
- `isolation_level=None` → explicit transaction control (no implicit
  Python-level transactions);
- bounded busy-retry: exponential backoff up to `max_retries`, then
  `DataBusyError`;
- `close()` rolls nothing back silently — it checkpoints the WAL
  (`wal_checkpoint(TRUNCATE)`) and closes every tracked connection;
  open transactions are lost (correct crash semantics: uncommitted
  work never survives);
- `integrity_check` / FK / journal probes in `health()` — health
  never raises.

### Transactions and savepoints

```python
with engine.transaction():            # BEGIN
    engine.execute(...)
    with engine.transaction():        # SAVEPOINT (nested)
        engine.execute(...)           # raise here → inner rolls back,
    # ...                            # outer continues
# outer commits
```

- depth tracked per connection; out-of-order close →
  `DataTransactionError`;
- `TransactionHandle.commit()/rollback()` are idempotent-guarded
  (double commit raises);
- **atomicity**: a failed statement inside a transaction leaves the
  transaction usable; a failed *migration step* rolls back DDL +
  history row together (see schema-migrations).

### Error mapping (`_run`)

| sqlite3 error | mapped to | code |
|---|---|---|
| `IntegrityError` (unique) | `DataIntegrityError` | `UNIQUE_VIOLATION` |
| `IntegrityError` (FK) | `DataIntegrityError` | `FOREIGN_KEY_VIOLATION` |
| `IntegrityError` (not null) | `DataIntegrityError` | `NOT_NULL_VIOLATION` |
| `OperationalError` busy/locked (after retries) | `DataBusyError` | `DATA_BUSY` |
| other `OperationalError` | `DataConnectionError` | `DATA_CONNECTION` |
| `DatabaseError` | `DataError` | `DATA_DATABASE` |

Operations on a closed engine raise `DataConnectionError`
(`database engine is closed`).

## PostgresEngine — declared, unavailable

`PostgresEngine.connect(...)` raises `NotImplementedError` with an
explicit message. The class exists so the interface boundary is real
and reviewable; **it is not implemented and no test claims it runs.**
A future implementation only needs to satisfy `DatabaseEngine` —
repositories, migrations and the module do not change.

## Evidence

`tests/test_data_database.py` (connection lifecycle, pragmas, error
mapping, health) and `tests/test_data_transactions.py` (nesting,
savepoint rollback, crash persistence, WAL visibility).
