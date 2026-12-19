# Scheduling

## Kinds & time semantics

| kind | requirement | next run |
|------|-------------|----------|
| `one_time` | `start_at` | once, then none |
| `interval` | `interval_seconds ≥ 1` | whole-minute aligned, no drift |
| `hourly` | `minute` | next clock hour |
| `daily` | `hour` + `minute` | next local occurrence |
| `weekly` | `weekday 0..6` (Mon=0) + `hour/minute` | next local occurrence |

All computation is timezone-aware (`zoneinfo` IANA names);
`next_run_at` is stored in UTC (`+00:00`) with a parallel epoch
column for indexed due-work queries. Unknown timezones raise
`ScheduleError` at creation — never a silent UTC fallback.

## Missed-run policies (restarts, downtime)

When a due instant is older than the missed threshold:

* **`SKIP`** (default) — record a `skipped` run row with note
  `missed_policy=skip (N missed)`, advance to the next future slot.
* **`RUN_ONCE`** — enqueue exactly one catch-up task (idempotency
  key `sched:{id}:{planned_at}` prevents doubles).
* **`CATCH_UP_BOUNDED`** — enqueue up to `min(missed, max_catchup)`
  (default cap 5) — bounded, never a thundering herd.
* **`REJECT`** — no execution; schedule enters `ERROR` state with a
  `rejected` run row (operator decides).

## Overlap prevention

Before firing: active runs of the schedule (`bg_schedule_runs`
with status `enqueued` whose tasks are still active) vs
`max_concurrent` (default 1). Over → `skipped` run row with reason
`overlap: concurrent run in flight`. The window is also protected
by idempotency keys, so a double tick cannot double-enqueue.

## Durability & recovery

* `create/pause/resume/remove` are persisted (`bg_schedules`);
  `remove` disables (rows retained for audit).
* `Scheduler.recover()` (called by `RecoveryManager` at startup)
  revalidates `next_run_at` values and repairs missing/absurd
  ones; the recovery report counts `schedules_recovered`.
* Every fire emits `background.schedule_fired` **after** the
  enqueue commits; errors set `state=error` +
  `background.schedule_error` (one bad schedule never kills the
  loop — it is caught per-row inside `tick`).
