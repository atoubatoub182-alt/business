# Crash recovery — never assume side effects are safe

`RecoveryManager.run()` executes at `activate()` (before any worker
starts; `auto_recovery` config) and on demand (`mod.run_recovery()`).
Order matters: **durable updates first, then the audit row, then
the event** — `background.recovery_completed` is emitted only after
everything landed.

## Phases

1. **Expired leases** — `CLAIMED/RUNNING` rows with
   `lease_expires ≤ now` → `INTERRUPTED` (ownership lost is made
   visible, never left as a ghost claim). Counted as
   `leases_expired`.
2. **Interrupted judgment by declared side effect**:
   * `pure` / `idempotent` (attempts < max) →
     `INTERRUPTED → RECOVERY_PENDING → QUEUED` (requeued);
   * `at_most_once` → **never re-run**:
     `DEAD_LETTERED` (+ dead-letter row, default) or `FAILED`,
     counted `unsafe_manual`;
   * idempotent but retries exhausted → `DEAD_LETTERED`.
3. **Retry windows elapsed during downtime** → promoted to
   `QUEUED` (`retry_wait_promoted`).
4. **Scheduler reconcile** — `Scheduler.recover()` revalidates
   `next_run_at` (`schedules_recovered`).
5. **Workflow reconcile** — in-flight tasks untouched, missed
   terminal syncs re-applied, ready nodes relaunched under fresh
   idempotency keys (`workflows_recovered`).
6. **Outbox visibility** — pending count reported; the dispatcher
   drains after start (`outbox_pending`).
7. **Integrity scan** — active-without-lease rows, orphan attempts
   (`problems[]` — empty in the healthy case).

## Report

`RecoveryReport.as_dict()`:
`{interrupted_tasks, requeued, unsafe_manual, leases_expired,
retry_wait_promoted, workflows_recovered, schedules_recovered,
outbox_pending, problems, started_at, finished_at}` — persisted to
`bg_audit` (`recovery.completed`) and emitted as an event.

## Restart proof

`test_shutdown_during_work_recovers_after_restart` and the
fault-injection lease test prove: after a mid-flight kill, the task
reappears (never lost), stale owners cannot write, and recovery
routes it to a safe state.
