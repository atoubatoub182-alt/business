# Lifecycle Documentation

Two explicit state machines drive the core: one for **modules**, one
for the **engine**. Every transition is validated; invalid transitions
raise (`InvalidTransitionError` / `CoreStateError`) and never mutate
state. The tables below are the actual constants
(`MODULE_TRANSITIONS`, `CORE_TRANSITIONS` in `omar_core.lifecycle`),
inspectable at runtime and locked by tests.

## 1. Module states

```
DISCOVERED → VALIDATED → REGISTERED → INITIALIZING → ACTIVE ⇄ SUSPENDED
     │           │            │             │            │         │
     │           │            │             └─────┬──────┴────┬────┘
     │           │            │                   │           │
     │           │            ├─────────────► STOPPING ◄──────┘
     │           │            │                   │
     │           │            ▼                   ▼
     │           │         STOPPED ◄──────── FAILED
     │           │            │
     └───────────┴────────────┴───► REMOVED   (terminal)
```

| From | Allowed transitions |
|---|---|
| `DISCOVERED` | `VALIDATED`, `FAILED`, `REMOVED` |
| `VALIDATED` | `REGISTERED`, `FAILED`, `REMOVED` |
| `REGISTERED` | `INITIALIZING`, `STOPPED`, `FAILED`, `REMOVED` |
| `INITIALIZING` | `ACTIVE`, `FAILED`, `STOPPING` |
| `ACTIVE` | `SUSPENDED`, `STOPPING`, `FAILED` |
| `SUSPENDED` | `ACTIVE`, `STOPPING`, `FAILED` |
| `STOPPING` | `STOPPED`, `FAILED` |
| `STOPPED` | `INITIALIZING` (restart), `REMOVED` |
| `FAILED` | `INITIALIZING` (recovery), `STOPPED`, `REMOVED` |
| `REMOVED` | *(none — terminal)* |

Notes:

- **No-op transitions are rejected** (`ACTIVE → ACTIVE` raises) so
  callers cannot mistake an idempotent API for a real transition.
- `STOPPED` is quiescent: it cannot fail, only restart or be removed.
- `SUSPENDED → STOPPED` is invalid — you must pass through
  `STOPPING` (the manager enforces this; never hand-roll states).
- Hook failures do not corrupt state: `suspend`/`resume` run the hook
  first and only transition on success; `initialize`/`activate`
  transition to `FAILED` (with cleanup) on exception; `shutdown`
  failure yields `STOPPING → FAILED`.

### Who drives transitions

Only the `ModuleManager` (plus its validation helper
`assert_module_transition`). Modules never set states themselves —
they implement hooks, the manager observes outcomes.

### History

Every transition appends a `HistoryRecord(entity, from_state,
to_state, timestamp, reason, error)`:

```python
engine.modules.history("market.data")
# DISCOVERED→VALIDATED→REGISTERED→INITIALIZING→ACTIVE→STOPPING→STOPPED
```

The engine keeps its own core history: `engine.history()`.

## 2. Core states

```
CREATED ──► INITIALIZING ──► RUNNING ⇄ DEGRADED
              │  │  │           │        │
              │  │  │           └───┬────┘
              │  │  │               ▼
              │  │  └──► FAILED     SHUTTING_DOWN ──► STOPPED
              │  │         │ ▲                             │
              │  │         └─┘ (restart: STOPPED/FAILED    │
              │  │              → INITIALIZING)            │
              └──────────────► SHUTTING_DOWN ◄─────────────┘
```

| From | Allowed transitions |
|---|---|
| `CREATED` | `INITIALIZING`, `STOPPED` |
| `INITIALIZING` | `RUNNING`, `DEGRADED`, `FAILED`, `SHUTTING_DOWN` |
| `RUNNING` | `DEGRADED`, `SHUTTING_DOWN`, `FAILED` |
| `DEGRADED` | `RUNNING`, `SHUTTING_DOWN`, `FAILED` |
| `FAILED` | `INITIALIZING` (recovery), `SHUTTING_DOWN`, `STOPPED` |
| `SHUTTING_DOWN` | `STOPPED`, `FAILED` |
| `STOPPED` | `INITIALIZING` (restart) |

### Engine API ↔ states

| Call | Behavior |
|---|---|
| `start()` while `RUNNING`/`DEGRADED` | idempotent — returns health, re-initializes nothing |
| `start()` while `INITIALIZING`/`SHUTTING_DOWN` | `CoreStateError` (reentrancy guard) |
| `start()` from `CREATED`/`STOPPED`/`FAILED` | full startup; `FAILED` modules from the previous run are retried |
| `stop()` while `CREATED`/`STOPPED` | idempotent no-op |
| `stop()` while `INITIALIZING` | `CoreStateError` |
| `stop()` with failing modules | all modules still stop; state reaches `STOPPED`; `CoreShutdownError` raised afterwards |
| `restart()` | `stop()` (if needed) + `start()` |

### Degraded vs failed

- **`DEGRADED`** — startup completed, but one or more *optional*
  modules are `FAILED`. The core keeps serving everything that is
  healthy; `core.degraded` is emitted with `failed_modules`.
- **`FAILED`** — a `critical=True` module failed to initialize (own
  failure or required dependency failure). Everything started is
  rolled back; `CoreInitializationError` is raised;
  `core.failed` emitted. Recovery = fix + `start()` again.

## 3. Module failure propagation timeline

```
provider.initialize() raises (optional module)
  → cleanup provider scope + owned services
  → provider: INITIALIZING → FAILED (error recorded, module.failed event)
  → for each transitive REQUIRED dependent (sorted, deterministic):
        dependent → FAILED (DependencyError "Required dependency … failed")
        if dependent is critical → rollback all started → raise
  → unrelated modules continue initializing
```

STOPPED dependents from a previous run are not force-marked; they fail
naturally at their own turn when runtime validation reports the
provider is not `ACTIVE`.

## 4. Idempotency and re-entry summary

| Operation | Idempotent? |
|---|---|
| `engine.start()` while running | yes — no re-init |
| `engine.stop()` when stopped | yes |
| `manager.start()` repeated | yes — `ACTIVE` modules skipped |
| `suspend()` on suspended / `resume()` on active | yes (no-op) |
| `start_module()` on active | yes |
| module `initialize()` after `STOPPED`/`FAILED` | supported — hooks must be re-entrant |
| re-registering a `REMOVED` module id | supported (fresh record; history preserved) |
