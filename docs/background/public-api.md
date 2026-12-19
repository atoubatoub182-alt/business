# Public API — `BackgroundModule` facade

`register_handler(...)` is the **only** path to code execution.
Everything else reads or moves persisted state.

## Handlers & tasks
`register_handler(task_type, handler, payload_required=(), payload_schema=None,
side_effect="idempotent", retry_policy=None, queue_id=None,
max_concurrency=1, timeout_seconds=None, description=None, tags=(), max_handlers=200)`
`unregister_handler(task_type)` · `is_registered(t)` ·
`registered_types()` · `get_handler(task_type)`
`submit(task_type, payload, *, idempotency_key, priority, queue_id,
delay_seconds, correlation_id, causation_id) → EnqueueResult`
`create_task` (alias) · `task_info(id)` · `cancel_task(id)` ·
`pause_task(id)` · `resume_task(id)` · `retry_task(id, …) → bool`
`tasks(status=…, task_type=…, queue_id=…, workflow_id=…,
include_payload=False, limit=100)` — payload redacted unless asked
`enqueue(...)` (queue-level alias)

## Queues
`list_queues()` · `queue_info(q)` · `create_queue(q, …)` ·
`pause_queue` · `resume_queue` · `drain_queue` · `shutdown_queue`
· `queue_depth(q)`

## Scheduler
`add_schedule(schedule_id, payload, task_type=None, *, kind,
start_at, interval_seconds, hour, minute, weekday, tz,
missed_run_policy) → bool` · `update_schedule` · `remove_schedule`
· `list_schedules()` · `schedule_runs(sid, limit)` ·
`run_schedule_now(sid)`

## Workflows
`start_workflow(name, nodes, input=…, *, idempotency_key,
failure_policy) → WorkflowInfo` · `workflow_info(id)` ·
`workflows(status=…)` · `get_workflow(id)` (nodes + results)
`advance_workflow(id) → AdvanceReport` · `cancel_workflow(id)`
`retry_workflow(id)` · `recover_workflows() → list[str]`

## Outbox & routes
`outbox.drain_once()` · `outbox.replay(...)` · `outbox.pending()` ·
`outbox.status()` · `add_route(topic_pattern, task_type, …)` ·
`remove_route(route_id)` · `list_routes()`

## Monitoring & lifecycle
`snapshot()` (full metrics dict) · `health() → ModuleHealth` ·
`run_recovery() → RecoveryReport` · `is_paused()` · `pause()` /
`resume()` (emergency intake gate, persisted) · `worker_status()`
`start()` / `stop()` (engine-level; modules start via the engine)
`service` / `background.engine` — `BackgroundEngineFacade` (the registry-visible service); supporting services: `background.registry|queues|scheduler|workflows|outbox|monitor|workers`.

All read methods work while paused; all mutating methods are explicit
and audited where sensitive.
