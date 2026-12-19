# Backup & Recovery

`omar_data.backup.BackupManager` — consistent snapshots with
checksums, **verified restore** in an isolated workspace.

## Creating a backup

```python
backup = engine.get_service("data.backup")

info = backup.backup_database()            # SQLite online backup
info = backup.backup_storage()             # file storage tree
info = backup.backup_all()                 # both + manifest
```

- **database**: uses `SqliteEngine.backup_to(dest)` — SQLite's online
  backup API against the *live connection* — a consistent snapshot
  even mid-write (works for `:memory:` too; a plain file copy of a
  WAL database does not);
- **storage**: copies blobs + sidecars into the backup workspace;
- each backup directory gets a `manifest.json` with file list,
  per-file **SHA-256**, sizes, timestamps and backend info;
- written to a `.tmp` workspace first, `os.replace`d into place —
  an interrupted backup never leaves a half-visible target;
- `keep=N` retention prunes oldest backups automatically.

## Verification (mandatory, not optional)

```python
info = backup.backup_database()         # -> BackupInfo(path, manifest)
problems = backup.verify_backup(info)   # [] == healthy
```

Verification re-hashes every file against the manifest, runs
`PRAGMA integrity_check` on the database copy (failures are reported
as `integrity check failed: …`, not raised as raw sqlite errors) and
reports missing/tampered files. **A file existing is never treated as
proof of restorability.**

## Restore — tested for real

```python
result = backup.restore_database(
    info, target_path=scratch_dir / "restored.sqlite3",
)
# {"verified": True, "restored": True, ...}
```

Rules (enforced by design and by tests):

1. restore writes into a **caller-supplied target directory** — the
   original database is never replaced during tests (the test suite
   restores into `tmp_path` and re-opens *that*);
2. restore **verifies first** — checksum mismatch aborts before any
   file is promoted;
3. after restore, the restored DB is opened and checked (tables
   readable, rows present) — `tests/test_data_backup.py` asserts
   data equality between original and restored copies;
4. failure mid-restore cleans its workspace and leaves the target
   untouched.

## Retention & failure handling

- `backup_all` failures remove the `.tmp` workspace (any exception —
  tested with an injected `RuntimeError`);
- `keep` (default 10) prunes by age/count after successful backups;
- every step emits `data.backup.*` events through redaction.

## Recovery runbook

1. **Assess**: `verify_backup(info)` — if problems, do not restore;
   take a fresh backup of the current state first.
2. **Restore**: `restore_database(info, target_path=...)` into a
   scratch file; check `result["verified"] and result["restored"]`.
3. **Validate**: open the restored file, run a smoke query
   (`SELECT COUNT(*)` on key tables), compare row counts with the
   manifest expectations.
4. **Promote**: only after validation, swap the file in place of the
   live database (operator action) and restart the engine.
5. **Storage files**: `restore_storage` follows the same
   verify-then-promote pattern.

## Evidence

`tests/test_data_backup.py` (26 tests): backup/verify/restore
roundtrip with data equality, tampered-file detection (checksum +
integrity_check), interrupted-backup cleanup, retention pruning,
` :memory:` backup, restore never touching the original DB.
