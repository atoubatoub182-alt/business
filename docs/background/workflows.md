# Workflows — durable DAG execution

## Definition

```python
mod.start_workflow("daily-report", [
    {"node_key": "fetch", "task_type": "acquire.fetch",
     "payload": {...}},
    {"node_key": "verify", "task_type": "evidence.verify",
     "depends_on": ["fetch"]},
    {"node_key": "publish", "task_type": "report.publish",
     "depends_on": ["verify"],
     "condition": {"gte": ["depends.verify.score", 5]}},
], input={"period": "FY2025"},
  failure_policy="stop_on_failure")
```

Nodes carry: `task_type` (must be registered), `payload`,
`depends_on` (node_keys), optional `condition`, `fan_out_field` +
`max_fan_out`, `compensation_type`, `queue_id`/`priority`.

## Validation at start (fail fast)

* duplicate `node_key` / unknown dependency → `WorkflowError`
* cycle (iterative DFS) → `WorkflowCycleError` with the cycle path
* node count > `max_workflow_nodes`, depth > `max_workflow_depth`,
  fan-out > `max_fan_out` → `WorkflowLimitError`
* unregistered node `task_type` → `HandlerNotRegisteredError`
  (module facade checks before anything is persisted)

## Execution modes

* **Sequential** — each node launches when its dependencies are
  `SUCCEEDED`; results flow as `depends.<key>.<field>` into
  conditions and payloads (`input` merged in).
* **Parallel** — independent siblings launch together (bounded by
  global/per-type concurrency).
* **Conditional** — declarative condition language (no code exec):
  `{"all": […]}`, `{"any": […]}`, `{"not": …}`,
  `{"eq|ne|gt|lt|gte|lte": [path, value]}`, `{"exists": path}`.
  Conditions evaluate **only after dependencies are terminal**
  (results don't exist while they run); false → node `SKIPPED`
  (workflow can still succeed).
* **Fan-out / fan-in** — `fan_out_field` expands a list payload
  into ≤ `max_fan_out` child tasks (idempotency
  `wf:{id}:{key}:a{n}:{i}`), children share the parent node id with
  `execution_metadata.fan_out_parent`; the parent flips to
  `SUCCEEDED` only when **all** children succeed (aggregated
  `{"fan_out": [...]}` result). Fan-in nodes show
  `WAITING_FAN_IN` while siblings run.

## Advancing

`on_task_terminal(task)` (wired from the executor) updates the
node, then `advance()` launches newly-ready nodes and checks
completion. Advancing is lock-serialized; `advance` self-heals
nodes stuck `RUNNING` whose task already reached a terminal state.

## Recovery without re-runs

`WorkflowEngine.recover()` scans `RUNNING` workflows: in-flight
tasks are left alone; terminal-but-unsynced nodes re-apply their
outcome; `READY` nodes relaunch — idempotency keys include the
attempt counter, so relaunching after a crash creates a fresh task
while completed steps stay completed
(`test_recovery_does_not_rerun_completed_steps`).

## Outputs & status

`SUCCEEDED` stores every node's result as `output`; `FAILED`/
`BLOCKED` carry `error`. All node statuses are persisted
(`bg_workflow_nodes`) and inspectable via `get_workflow`.
