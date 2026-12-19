# Phase 1 Foundation Integration Audit

Scope: dependency/startup/shutdown order, event contracts,
persistence compatibility, security boundaries, cost/rate-limit
coordination, health aggregation, recovery — each exercised by an
integration workflow (A–F) in
`tests/test_phase1_integration_workflows.py`, all offline and
deterministic on a single SQLite file.

## Workflows

| # | Test | Covers |
|---|------|--------|
| A | `test_workflow_a_boot_dependency_shutdown_order` | six modules boot on one engine, 15 services resolve, module health OK, clean STOPPED shutdown |
| B | `test_workflow_b_event_contracts` | outbox bridge delivers terminal events; payloads never leak into events; `background.*` topic contract |
| C | `test_workflow_c_persistence_and_restart` | full state + custom queue survive engine restart; all modules healthy on the shared DB |
| D | `test_workflow_d_security_boundaries` | no import-path handlers; 128 KB payload rejected at admission; route ops audited |
| E | `test_workflow_e_cost_and_rate_limit_coordination` | budget emergency-stop denies before inference; background `ai.analyze` honors the same gate; `retry_after` honored by `decide_retry` |
| F | `test_workflow_f_recovery_and_health_aggregation` | expired-lease recovery requeues safely; module→engine health roll-up DEGRADED→OK |

## Findings

### 1. Dependency / startup / shutdown order — OK
* Module graph: `background → data.infrastructure`,
  `memory.knowledge → evidence.truth`,
  `data.acquisition → data.infrastructure (+optional events/config)`,
  `ai.intelligence → (optional events/config)`.
* Service resolution inside background handlers is **lazy**
  (`_LazyServices` resolves at execution time), so registration
  order between modules is irrelevant; core resolves declared
  `depends_on` before factories run.
* Shutdown order (engine-managed): background stops scheduler →
  final outbox drain → workers (bounded grace) → unsubscribes;
  registry cleanup invokes **no-arg** hooks (facade `close`/
  `shutdown` are deliberate no-ops — the module instance is never a
  service value).
* Workflow A proves: `engine.start()` → `HealthReport`, all
  services resolve, `engine.stop()` → `CoreState.STOPPED` with a
  `STOPPED` core health component.

### 2. Event contracts — OK (one doc correction)
* Bus: synchronous, in-memory, error-isolated;
  `Event(topic, payload, source, timestamp, sequence)`.
* Background upgrades engine-emitted events to **durable
  at-least-once** via the transactional outbox (2 s post-success
  dedup, bounded attempts, dead letters + replay) and routes
  external events into tasks with an effective-once key and a
  `background.*` loop guard.
* Contract verified in B: terminal events carry ids/types only —
  a secret placed in a task payload never appears in any event.
* **Correction applied**: the registry-visible facade service is
  `background.engine` (not `background.tasks` — that string is a
  *capability* prefix only). Supporting services:
  `background.registry|queues|scheduler|workflows|outbox|monitor|
  workers`. Docs (`public-api.md`, `core-engine-integration.md`)
  corrected.

### 3. Persistence compatibility — OK
* One `omar_data` SQLite (WAL) for all six modules; schemas are
  `CREATE … IF NOT EXISTS` via `TableSchema`, namespaced per module
  (`background` = 15 tables). No second engine anywhere in Phase 1.
* Workflow C: submit → succeed → stop → rebuild engine on the same
  directory → task row, custom queue and full module health all
  restored.

### 4. Security boundaries — OK
* Code execution only through registered, schema-validated handlers
  (`os.system`, `eval`, `subprocess.run` all rejected — D);
  no pickle/eval/import path in the engine.
* Payload size caps enforced at admission (128 KB rejected with a
  typed error — D); results above the inline limit become storage
  references; queries/loops bounded (see `security.md`).
* Sensitive operations audited (`bg_audit`: `route.added` verified
  in D; schedule/compensation/manual-retry/recovery likewise).

### 5. Cost / rate-limit coordination — OK
* `BudgetController.precheck/enforce_precheck` runs **inside**
  `InferenceService.complete()` before any provider request — deny
  wins (emergency stop, global/daily limits, per-request cap,
  request-count cap).
* Background `ai.analyze` has **no bypass**: with the budget
  stopped the task fails with the budget error (typed
  `BudgetStoppedError` surfaced in the task error) — E.
* Rate limits: `classify_failure` maps rate-limit signals to
  `rate_limited`, and `decide_retry(retry_after_seconds=…)` honors
  the provider hint verbatim (delay = 7.0 asserted — E).
* Honest note: rate-limit/backoff coordination is **per module**
  (ai budget, acquire rate-limiter); there is no cross-engine
  token-bucket — recorded as a limitation, not hidden.

### 6. Health aggregation — OK (one edge found & fixed)
* Per-module `ModuleHealth` → `engine.health()` `HealthReport`:
  `core`, `module.*`, `modules` (worst-status roll-up), services,
  dependencies. Workflow F asserts a DEGRADED background module
  degrades `module.background`, `modules` and the overall report,
  and that resuming restores OK.
* **Edge found by F and fixed**: `worker_count=0` (a legal config,
  0..64) reported `started=True, threads_alive=0` → monitor marked
  workers FAILED. `WorkerManager.status()` now exposes
  `configured`, and the monitor treats `configured == 0` as a
  deliberate healthy mode while still failing the real
  "started but all threads dead" case.

### 7. Recovery — OK
* Recovery runs at `activate` (auto) and on demand; ordering:
  durable updates → audit → event. Expired leases → `INTERRUPTED`,
  then side-effect-aware routing (`pure/idempotent` requeue,
  `at_most_once` never auto-replayed) → report with
  `problems[]` empty (F).
* Restart safety: C proves durable state survives; the
  fault-injection suite proves no loss / no invalid transitions /
  no stale writes under crashes mid-claim and mid-run.
* Test-only fix carried into this audit: `test_memory_temporal`
  used fixed-clock anchors that rot as the wall clock advances
  (relationship `created_at` is real-clock) — fixture now anchors
  to real time without weakening any no-look-ahead assertion.

## Verdict

All seven areas pass with deterministic, offline evidence. The two
findings raised by the audit (service-name documentation, zero-
worker health) are fixed; no blocking foundation issue remains.
