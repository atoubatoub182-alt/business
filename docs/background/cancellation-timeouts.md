# Cancellation & timeouts

## Cooperative cancellation

`CancelToken` (threading.Event-backed) is handed to every handler
via `TaskContext`:

```python
def handler(payload, ctx):
    for chunk in work:
        ctx.raise_if_cancelled()   # or check ctx.cancelled
        process(chunk)
    ctx.heartbeat()                # optional liveness signal
```

* `cancel_task(id)` on a `QUEUED/SCHEDULED` task → immediate
  `CANCELLED`.
* On a `RUNNING` task → `CANCEL_REQUESTED` (persisted) + token set;
  the worker observes it and the executor transitions to
  `CANCELLED` (attempt outcome `cancelled`).
* **Never force-killed**: Python threads cannot be safely killed;
  cancellation is cooperative and documented as such.

## Timeouts

* `timeout_seconds` per task (default from config
  `default_timeout_seconds`).
* The handler runs in an inner thread; the executor `join()`s with
  the timeout. On expiry:
  - the task is classified `TIMEOUT` (retryable, bounded),
  - the cancel token is set so the handler can exit if it
    cooperates,
  - the orphan thread is abandoned — it finishes or dies on its
    own; its late writes are fenced by generation (it no longer
    owns the task), so **no stale result can be recorded**.
* Documented limitation: orphan threads are not killed — see
  limitations.md.

## Shutdown during work

`shutdown` order: scheduler stop → outbox final drain → workers
stop (bounded grace `stop(timeout=)`), in-flight tokens cancelled.
Tasks still claimed keep their lease; the next startup's recovery
reclaims them (`INTERRUPTED → …`) — proven by
`test_shutdown_during_work_recovers_after_restart`.
