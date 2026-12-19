# Queues — admission, capacity, fairness

## Named queues

`default` and `maintenance` (CRITICAL priority, reserved for
recovery/compensation work) exist at startup; `create_queue` adds
more with `capacity`, `weight`, `max_concurrency`,
`max_payload_bytes`.

## Explicit admission — never silent drops

Every enqueue returns an `EnqueueResult`:

| code | meaning |
|------|---------|
| `admitted` | row committed (`QUEUED`/`SCHEDULED`) |
| `duplicate` | idempotency key matched an existing task |
| `queue_full` | queue at `capacity` |
| `backpressure` | global pending limit reached |
| `queue_paused` / `queue_draining` | intake refused |
| `payload_invalid` | payload failed JSON/size validation |

Rejected results carry `task_id=None` — a rejection can never be
mistaken for a task id.

## Idempotency

`idempotency_key` is unique per namespace: a repeated submission
returns the original task (`duplicate=True`) — the basis for
effectively-once producers.

## Pause / resume / drain / shutdown

* `pause_queue` — intake refused, existing depth preserved, no new
  claims; health reports DEGRADED while paused.
* `resume_queue` — intake restored.
* `drain_queue` — state `DRAINING`: claims stop (work finishes),
  intake refused; `remaining` depth is reported for operators.
* `shutdown_queue` — terminal state for intake.

## Fairness selection (observable)

`BackgroundStore.pick_next_task`:

1. candidate queues rotate round-robin (`dispatchable_queue_ids`);
2. within the candidate set, effective priority =
   `priority + min(aging_max_boost, floor(age/aging_seconds))` —
   starvation protection for old LOW tasks;
3. ties resolve by `created_epoch` (FIFO);
4. per-type concurrency caps are checked (and enforced atomically
   inside the claim transaction — no check-then-act races);
5. the chosen row carries `selection_reason`
   (`priority=3 aging_boost=+2 age=61s queue=default`) which lands
   in the worker dispatch log and `snapshot()["workers"]`.

## Bounds

`max_payload_bytes` (per queue, capped by config), global
`max_pending_tasks`, `default_queue_capacity`. Backpressure refuses
work instead of accumulating unboundedly.
