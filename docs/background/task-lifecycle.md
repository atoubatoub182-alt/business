# Task lifecycle — 14 states, validated transitions

## States

`CREATED, QUEUED, SCHEDULED, CLAIMED, RUNNING, RETRY_WAIT,
SUCCEEDED, FAILED, CANCEL_REQUESTED, CANCELLED, TIMED_OUT,
DEAD_LETTERED, INTERRUPTED, RECOVERY_PENDING`

Exported as `TaskStatus`; every transition is checked against
`VALID_TRANSITIONS` (`check_transition`) — illegal moves raise
`InvalidTransitionError` with the allowed set in `context`.

## Happy path

```
CREATED → QUEUED → CLAIMED → RUNNING → SUCCEEDED
```

* `SCHEDULED` for future work: `CREATED → SCHEDULED` at enqueue,
  `SCHEDULED → QUEUED` when the scheduler fires it.
* Result durability: the result row (inline JSON or storage
  reference) is committed **before** the `RUNNING → SUCCEEDED`
  transition — success is never reported without a durable result.

## Failure path

```
RUNNING → RETRY_WAIT → (backoff elapsed) → QUEUED → …
RUNNING → FAILED              (permanent / non-retryable)
RUNNING → DEAD_LETTERED       (retry budget exhausted)
RUNNING → TIMED_OUT           (deadline exceeded; may retry)
```

## Cancellation path

```
QUEUED/SCHEDULED → CANCELLED            (never started)
QUEUED/SCHEDULED → CANCEL_REQUESTED → CANCELLED
RUNNING → CANCEL_REQUESTED → CANCELLED  (cooperative; the token is
                                          set and the handler observes
                                          it — see cancellation doc)
```

A cancel that races a completion is resolved honestly: if the
result was produced first the task is `SUCCEEDED` (result exists),
otherwise `CANCELLED`.

## Interruption & recovery

```
CLAIMED/RUNNING → INTERRUPTED            (lease expired)
INTERRUPTED → RECOVERY_PENDING → QUEUED  (safe to re-run)
INTERRUPTED → DEAD_LETTERED/FAILED       (at_most_once — manual)
```

## Persistence

Every transition appends a row to `bg_task_transitions`
(microsecond-stamped, ordered) — the ledger can be replayed and
asserted edge-by-edge in tests (`assert_no_invalid_transitions`).
Terminal states are immutable except explicit manual re-queue
(`FAILED/TIMED_OUT/DEAD_LETTERED → QUEUED`, audited).
