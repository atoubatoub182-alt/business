# Persistence — 15 tables over `omar_data`

## Tables (namespace `background`)

| table | key contents |
|-------|--------------|
| `bg_tasks` | the 14-state row: payload JSON, lease/generation, retry, workflow/schedule links, result refs |
| `bg_task_attempts` | per-attempt outcome, duration, error category |
| `bg_task_transitions` | append-only ledger (μs-stamped) |
| `bg_results` | inline JSON **or** storage reference + size |
| `bg_queues` | queue defs + state + served counter |
| `bg_workers` | worker state, heartbeats, counters, last error |
| `bg_schedules` | kind/tz/next_run_epoch/missed policy |
| `bg_schedule_runs` | planned/fired/skipped/rejected rows |
| `bg_workflows` | status, failure policy, output |
| `bg_workflow_nodes` | node state, deps, condition, attempts, queue/priority |
| `bg_outbox` | pending/failed/delivered/dead-lettered events |
| `bg_outbox_attempts` | per-delivery attempt ledger |
| `bg_dead_letters` | task/outbox dead letters |
| `bg_routes` | event → task routes |
| `bg_audit` | sensitive-operation audit trail |

Schemas are declared as `TableSchema`/`ColumnDef`/`IndexDef` and
created idempotently (`CREATE … IF NOT EXISTS`) through
`RepositoryFactory` — same convention as phases 1.3–1.6.

## Atomic operations (raw SQL on `data.database`)

* `claim_task` — capacity guards + claim `UPDATE` inside one
  `engine.transaction()`;
* `transition` — ownership guards (lease token, generation) first,
  legality second, guarded `UPDATE … WHERE version/status` third —
  a lost race raises `StaleLeaseError` instead of corrupting state;
* `heartbeat`, `pick_next_task` (fair ordering with epoch math),
  due-work queries (`next_retry_epoch`, `lease_expires_epoch`,
  `next_run_epoch`) — all indexed.

## Integrity

`integrity_problems()` scans for active-without-lease rows and
orphan attempts; called on every recovery (empty = healthy).
Pagination/limits: list/`page`-style reads capped at 500 rows.

## Compatibility

No engine of our own: WAL SQLite through `omar_data`'s thread-local
connections, explicit transactions (`isolation_level=None`), soft
delete/version columns where the schema declares them. Restart
safety is exercised by every `make_background_engine` rebuild test.
