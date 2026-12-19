# Security & Isolation

## Namespace isolation — the boundary

Every row, cache key, vector record and file carries a namespace.
Isolation is enforced in **statements**, not by hiding names:

```python
from omar_data import assert_namespace_access, NamespaceGuard

assert_namespace_access("finance", "finance.instruments")  # ok
assert_namespace_access("finance", "treasury")             # NamespaceError
assert_namespace_access("finance", "financex")             # prefix confusion → error
```

- repositories stamp `namespace = ?` into **every** WHERE clause —
  cross-namespace `get/update/delete` cannot see or touch foreign
  rows (tested: update/delete from another namespace are no-ops);
- composite primary key `(namespace, id)` lets identical logical ids
  coexist per tenant without leaking;
- `NamespaceGuard` additionally records denials with actor + reason
  for audit;
- table-name hiding is explicitly **not** considered security —
  identifiers are validated against a strict grammar instead
  (injection impossible through names), and values are always bound
  parameters.

## Sensitive-data classification

```python
from omar_data import classify_field, classify_payload, redact_payload

classify_field("api_key")     # "secret"   (password, token, cvv, ssn…)
classify_field("email")       # "confidential"
classify_field("balance")     # "internal"
classify_field("id")          # "public"
classify_payload({...})       # highest tier present
redact_payload({...})         # shared omar_ai.redaction scrubbing
contains_secret_payload(...)  # post-redaction check
```

- redaction reuses **one implementation** (`omar_ai.redaction`):
  key-based + value-based scrubbing of registered secrets and
  credential-shaped strings;
- `ProvenanceStore` redacts audit payloads *before* emit — defense in
  depth even if a caller wires a raw callback;
- module `_emit` redacts every event payload leaving the data layer.

## Resource limits

`ResourceLimits` (service `data.limits`, config under `limits.*`):

| Limit | Default | Enforced on |
|---|---|---|
| `max_page_size` | 500 | `page()`, `list(limit=…)` → `DataLimitError` |
| `max_rows_per_statement` | 10 000 | `insert_many` (checked before writing) |
| `max_blob_bytes` | 10 MiB | storage `put` |
| `max_vector_dimension` | 4 096 | vector upsert/search → `DataLimitError` |
| `max_storage_bytes` | 1 GiB | storage quota (→ `QuotaExceededError`) |

## Path & file safety

- `safe_join(root, *parts)` rejects `..`, absolute paths, null bytes
  and separator tricks;
- storage keys are content-addressed under the resolved root —
  `verify`-style audits confirm every file lives under the root;
- `secure_tempfile` / `secure_tempdir` create private files (0600)
  and directories (0700) for sensitive scratch work.

## Secrets hygiene

- no API keys or secrets in code, config defaults or Git files
  (Phase 1.2 rule, unchanged);
- logs/events go through redaction; `.env` / `*.local.json` are
  git-ignored;
- backup manifests contain checksums, never contents of secret fields.

## Evidence

`tests/test_data_security.py` (34 tests): cross-namespace attempts
(CRUD + storage + cache), prefix-confusion, classification tiers,
redaction of registered secrets in audit payloads, temp-file
permissions, SQL-injection-shaped identifiers rejected, limits.
