# Security boundaries

## Registered handlers only — no arbitrary code

Execution resolves through `TaskRegistry`:
`submit("os.system", …)` → `HandlerNotRegisteredError`. There is no
import path, no `eval`/`exec`, no pickle: payloads are JSON objects
validated with `validate_payload` (type + size) and, per handler,
an optional declarative `payload_schema` (`{field: json_type}`) +
`payload_required`. Handler signatures are inspected at
registration (must accept `(payload, context)`).

## Size & count caps

* `max_payload_bytes` (config, per-queue cap cannot exceed it);
* result inline limit — larger results become **storage references**
  (`bg_results.result_ref`), never unbounded blobs in task rows;
* registry bounded (`max_handlers`), routes/dead-letter/audit
  queries bounded (`limit ≤ 500`);
* workflow node/depth/fan-out limits; global pending limit.

## Redaction & audit

* `error_message` truncated to 900 chars; route/outbox errors to
  300; audit details JSON-serialized with bounded defaults;
* sensitive operations audited in `bg_audit`: `schedule.created/
  removed`, `route.added`, `task.manual_retry`,
  `workflow.compensation_enqueued`, `recovery.completed` —
  actor + object + detail;
* task payloads never appear in event payloads (only ids, types,
  counts) — events stay redaction-safe.

## Isolation

* persistence is namespaced (`background` namespace via
  `omar_data`) — other modules cannot read/write these rows through
  their repositories;
* workspace scoping for task context remains `omar_memory`'s job
  (adapters pass through, never widen);
* cross-module adapters resolve services through the module context
  only — no raw registry/engine access inside handlers.

## AI budget & rate limits

`ai.analyze` runs through `InferenceService.complete()`, which
executes `budget.enforce_precheck()` **before** any provider call —
the background layer adds no bypass path; a stopped/exhausted budget
fails the task (bounded retries at most), proven by
`test_ai_budget_blocks_when_budget_denies`.
