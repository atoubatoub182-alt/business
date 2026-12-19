# Workers — threading, leases, fencing, heartbeats

## Concurrency limits

* `global_concurrency` — max tasks executing at once (shared
  capacity slot taken before claiming).
* `per_type_concurrency` — max concurrent tasks of one
  `task_type`, enforced **inside the claim transaction**
  (`SELECT count → UPDATE` under `engine.transaction()`), so
  concurrent workers cannot race past the cap.
* `max_concurrency` per queue — same transactional guard.

## Claims, leases, fencing

`claim_task` (atomic):

```
UPDATE bg_tasks SET status='claimed', lease_token=?, lease_owner=?,
  lease_expires_at=?, execution_generation=generation+1, version+1
WHERE task_id=? AND status='queued'
```

* **Lease**: `lease_seconds` (≥ heartbeat interval); heartbeats
  while running extend it.
* **Fencing**: every subsequent mutation must present both the
  current `lease_token` AND `execution_generation`. A stale writer
  (old token/generation) gets `StaleLeaseError` *before* any
  transition validation — ownership errors dominate.
* Concurrent claim races: exactly one winner per task (proven by
  `test_concurrent_claim_single_winner`).

## Heartbeats

A per-task heartbeat thread fires every `heartbeat_interval_seconds`
while executing: `heartbeat_at` + lease extension on the task row
and `heartbeat_at` on the worker row. A worker crash stops
heartbeats → the lease expires → recovery reclaims (never a
permanent ghost claim).

## Dispatch log (observable selection)

Each claim appends
`{worker_id, task_id, task_type, queue_id, reason, at}` — the last
20 entries surface in `workers.status()["dispatch_log"]`, so
"why did this run now" is answerable.

## Failure isolation

A handler exception (even `BaseException` subclasses) is caught at
the executor boundary: attempt finalized, task transitioned, worker
records `last_error` and keeps serving. One poison task never stops
the pool (proven by the worker-crash fault test).
