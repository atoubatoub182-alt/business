# Configuration

Configured under the module id (`modules.background` in engine
config). `BackgroundConfig.from_mapping` validates **everything at
startup** — unknown keys are rejected (no silent typos).

## Settings

| key | default | notes |
|-----|---------|-------|
| `enabled` | true | false ⇒ no threads; submissions still persist |
| `namespace` | background | persistence isolation |
| `worker_count` | 2 | 0..64, **restart required** |
| `heartbeat_interval_seconds` | 5 | must be ≤ lease |
| `lease_seconds` | 30 | ≥ heartbeat |
| `tick_interval_seconds` | 0.05 | dispatch wait |
| `max_pending_tasks` | 5000 | global backpressure |
| `default_queue_capacity` | 1000 | per-queue default |
| `max_payload_bytes` | 65536 | hard payload cap |
| `max_result_inline_bytes` | 8192 | above ⇒ storage ref |
| `aging_seconds` / `aging_max_boost` | 30 / 3 | fairness boost |
| `global_concurrency` | 8 | ≥ 1 |
| `per_type_concurrency` | 4 | ≥ 1 |
| `max_fan_out` / `max_workflow_nodes` / `max_workflow_depth` | 50/200/20 | ≥ 1 |
| `retry.*` | 3 attempts, 1s base, 60s cap, 0.2 jitter | validated |
| `default_timeout_seconds` | 300 | |
| `scheduler_tick_seconds` | 0.1 | |
| `missed_run_policy` | skip | skip/run_once/catch_up_bounded/reject |
| `max_catchup` | 5 | bounded catch-up |
| `outbox_batch_size` / `outbox_poll_seconds` / `outbox_max_attempts` | 50 / 0.1 / 5 | |
| `auto_recovery` | true | run recovery at activate |
| `unsafe_interrupt_action` | dead_letter | dead_letter\|fail for at_most_once |
| `redact_logs` | true | |

## Failure behavior

Invalid values (`worker_count=99`, `lease < heartbeat`, unknown
`missed_run_policy`, bad retry block) raise
`BackgroundConfigError` during module initialize. Because the
module is **optional** (`critical=false`), the core starts
`DEGRADED` with the module in `FAILED` state and
`health()=FAILED` — visible, never silently "fine".

## Restart-required

`worker_count`, `namespace`, `enabled` — read once at initialize;
changing them requires a module restart (documented here and in
the module docstring).
