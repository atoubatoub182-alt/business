# Testing — Data Layer

## Running

```bash
# data layer only
python3 -m pytest tests/test_data_*.py -o addopts=""

# full platform (Phase 1.1 + 1.2 + 1.3)
python3 -m pytest tests/ -o addopts=""
```

`-o addopts=""` overrides the repo's quiet default so counts print.

**Current status: 1 223 passed, 0 failed** (788 prior-phase +
435 data) — see the root README for the breakdown.

## The 29 groups → files

| # | Group | File |
|---|---|---|
| 1–2 | database engine, connection lifecycle | `test_data_database.py` |
| 3–4 | transactions, concurrent access | `test_data_transactions.py` |
| 5 | repository layer | `test_data_repository.py` |
| 6 | schema validation | `test_data_schema.py` |
| 7–8 | migration engine, migration recovery | `test_data_migrations.py` |
| 9–11 | file storage, atomic writes, path traversal | `test_data_storage.py` |
| 12–13 | cache integration, cache isolation | `test_data_cache.py` |
| 14–16 | vector storage, similarity search, dimension validation | `test_data_vectors.py` |
| 17–18 | data versioning, provenance | `test_data_versioning.py` |
| 19 | data integrity | `test_data_integrity.py` |
| 20–21 | backup, restore | `test_data_backup.py` |
| 22–23 | security, resource limits | `test_data_security.py` |
| 24 | failure injection | `test_data_failure.py` |
| 25–27 | core integration, AI integration, multi-engine isolation | `test_data_integration.py` |
| 28 | performance | `test_data_performance.py` |
| 29 | full regression | whole `tests/` suite |

Shared helpers live in `tests/data_utils.py` (`make_engine`,
`make_data_engine`, `make_ai_and_data_engine`, sample schemas).

## What is actually exercised

Real failure paths, not only happy paths:

- closed engines, constraint violations, syntax errors;
- mid-transaction **process crash** (connection killed with the
  transaction open → uncommitted rows gone after reopen);
- failed migrations: rollback of DDL + history, retry, tamper
  detection;
- corrupted blobs/sidecars, quota breaches, interrupted atomic writes
  (`os.replace` monkeypatched to throw);
- cross-namespace access attempts (repository, storage, cache);
- injected `RuntimeError`s proving cleanup paths;
- 8-thread cache stampede (loader must run exactly once);
- concurrent multi-engine writes with zero cross-talk.

Constraints honored by the suite:

- **no internet, no paid accounts** — mock AI provider only;
- plain pytest, no plugins;
- stdlib-only runtime;
- restore tests never touch the original database.
