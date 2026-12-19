# Storage Engine

`omar_data.storage.FileStorageEngine` — the one local file store for
blobs + metadata. Nothing else in the platform writes ad-hoc files.

## Layout

```
<root>/
└── <namespace>/<safe-key-path>/<sha256(key)>.blob      # content
                                 /<sha256(key)>.meta.json # metadata
```

- key paths are sanitized (`safe_join`): `..`, absolute paths, null
  bytes and separators are rejected (`DataValidationError`) — a
  malicious key can never escape the root;
- filenames are content-addressed (SHA-256 of the key) → no
  collisions, no traversal, no overwrite-by-rename races;
- `.tmp` workspaces live under the root and are excluded from index
  scans; leftovers are cleaned on open.

## API

```python
storage = engine.get_service("data.storage")
storage.put("finance", "report-2026", b"...", metadata={"kind": "pdf"})
data = storage.get("finance", "report-2026")     # verifies checksum
storage.get_json("finance", "cfg") / get_text(...)
storage.delete("finance", "report-2026")         # True/False
storage.delete_namespace("finance")              # bulk cleanup
storage.list("finance", prefix="report-")
storage.stats()      # objects, total_bytes, per-namespace bytes
storage.verify()     # disk-scan: problems list, [] == healthy
```

## Guarantees (each tested)

| Guarantee | How |
|---|---|
| atomic writes | write to `.tmp` → `fsync` → `os.replace` (POSIX-atomic) — readers never see a half file |
| crash safety | killing the writer mid-replace leaves the old file or the new file, never a torn one |
| integrity | SHA-256 recorded in the sidecar, re-verified on **every read**; mismatch → `StorageError(STORAGE_CORRUPT)` |
| verification is index-independent | `verify()` scans sidecars on disk directly: corrupt meta → `corrupt_meta`, blob without meta → `orphan_blob`, meta without blob → `missing_blob`, hash mismatch → `checksum_mismatch` |
| quotas | global `quota_bytes` + optional per-namespace quotas; `put` beyond quota → `QuotaExceededError` *before* any bytes land |
| safe deletion | delete removes blob + sidecar together; missing key → `False` (no exception) |
| retention | `RetentionPolicy(max_age_days=, max_bytes=, keep=, min_age_hours=)` + `apply_retention(policy)` — oldest-first, never deletes newer than `min_age` |

## Statistics & growth

`stats()` returns `objects`, `total_bytes` (sidecars included —
measured `stored_bytes ≥ logical_bytes` in the perf run) and
`namespace_bytes` for per-tenant accounting.

## Evidence

`tests/test_data_storage.py` (40 tests): roundtrip, corruption,
crash-mid-write, traversal, quotas, retention, concurrency.
Measured numbers: [performance.md](performance.md).
