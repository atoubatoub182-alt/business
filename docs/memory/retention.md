# Retention & Cleanup

`RetentionService` (`retention.py`) — configurable classes, dry-run
by default, evidence- and dispute-safe, integrity-gated.

## Classes & defaults

| Object | Class | TTL |
|--------|-------|-----|
| entity, fact | `permanent` | none — never auto-eligible |
| relationship, event, analysis, search_doc | `durable` | none (archive-only paths) |
| observation | `short_term` | 180 days |
| task_context | `ephemeral` | 7 days after expiry/completion |

TTLs configurable at construction (`ttls=…`); classes via
`retention_for(record_class)`.

## Preview (default) & execute

```python
mod.preview_cleanup("ephemeral")            # dry-run report
mod.execute_cleanup("ephemeral")            # still dry-run!
mod.execute_cleanup("ephemeral", dry_run=False)  # real run
```

- Every run persists an audit row (`memory_cleanup_runs`,
  queryable via `retention.operations()`).
- `execute_cleanup(dry_run=False)` runs `integrity_check()`
  **before** touching anything: a broken graph → `status="blocked"`,
  `affected=0`, event `memory.cleanup_completed{status: blocked}`.

## Safety rules (tested)

- `_eligible` refuses: disputed knowledge, evidence-linked records,
  active task contexts, rows without a TTL or timestamp.
- Facts/entities are in `permanent` → previews never list them.
- Evidence and disputed facts survive any cleanup sequence; hard
  delete applies only to expired, completed, evidence-free task
  contexts.
- `memory.retention_archived` / `memory.cleanup_completed` events
  carry `schema: memory.v1`.

## Archival & restore (logical, reversible)

```python
mod.retention.archive("fact", fact_id)   # status=ARCHIVED, +version
mod.retention.restore("fact", fact_id)   # back to ACTIVE
```

Rows are never physically deleted by archival — archived facts
remain queryable with `search(status="archived")`. Revisions keep
the full history either way.

## Duplicate consolidation

`consolidate_duplicates()` groups facts by
(subject, predicate, value, units, currency, validity), keeps the
evidence-linked member, and **archives** the rest (never deletes).
Evidence refs stay on the kept fact; the duplicates remain in
history.

## Why audit history survives

Original evidence refs are immutable columns; archival changes
status only; disputed knowledge has no auto-removal path; the
integrity gate prevents cleanup from breaking graph references.
