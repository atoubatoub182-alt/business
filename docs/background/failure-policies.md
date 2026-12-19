# Workflow failure policies

Set per workflow (`failure_policy=`), evaluated when any node ends
`FAILED` (task exhausted its own retries first):

## `STOP_ON_FAILURE` (default)

Dependent nodes never launch (stay `PENDING`), workflow →
`BLOCKED` with `blocked: stop_on_failure`. Independent branches
that already finished keep their results (nothing is rolled back
automatically — see compensation).

## `CONTINUE_INDEPENDENT`

Siblings that don't depend on the failed node keep running;
nodes downstream of the failure are `SKIPPED`
(`{"skipped": "upstream_failed"}`). Workflow ends `FAILED` (the
failure is visible — success is never faked) after remaining
branches settle.

## `RETRY_FAILED_STEP`

The failed node returns to `PENDING` and relaunches under a fresh
idempotency key (`…:a{n+1}`) — the node's attempt counter grows,
so relaunch is bounded by how many times the policy is willing to
loop in a single advance pass; task-level `retry_policy` remains
the primary retry mechanism (double protection, both bounded).

## `COMPENSATION_REQUIRED`

Completed steps that declare `compensation_type` get compensation
tasks enqueued on the **maintenance** queue (CRITICAL priority) in
reverse order, each with idempotency `wf:{id}:comp:{key}`; every
enqueue is audited (`workflow.compensation_enqueued`); the
workflow transitions `COMPENSATING → BLOCKED`
(`error: compensation required`) for operator confirmation.

## `MANUAL_INTERVENTION`

Workflow → `BLOCKED` immediately on first failure with
`blocked: manual_intervention`; no automatic relaunch. Operators
inspect nodes via `get_workflow`, fix the cause, and (if desired)
re-drive with `retry_task` on the failed node's task.

## Common to all

* Failure detection happens only after the task reached a terminal
  state — a `RETRY_WAIT` task is still in flight, not failed.
* Blocked/failed workflows emit
  `background.workflow_blocked` / `workflow_failed` through the
  outbox (durable, observable).
