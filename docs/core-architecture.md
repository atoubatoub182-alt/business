# Core Architecture

This document describes the **implemented** Core Architecture of
AI OMAR Ω as it exists in `omar_core` (v1.0.0, core API `1.0.0`).

## 1. Components at a glance

```
                        ┌──────────────────────────────┐
                        │         CoreEngine           │
                        │  (omar_core.engine)          │
                        │  CREATED → INITIALIZING →    │
                        │  RUNNING/DEGRADED → STOPPED  │
                        └──────┬───────────┬───────────┘
                               │           │
              ┌────────────────┘           └────────────────┐
              ▼                                            ▼
   ┌─────────────────────┐                      ┌─────────────────────┐
   │    ModuleManager    │◄──────────plan──────│ DependencyManager   │
   │ (omar_core.manager) │                      │(omar_core.depend.)  │
   │ discovery/register  │                      │ graph · cycles ·    │
   │ lifecycle · history │                      │ versions · orders   │
   │ failure isolation   │                      └─────────────────────┘
   └───┬─────────────┬───┘
       │             │
       ▼             ▼
┌──────────────┐  ┌──────────────────────────────────────────┐
│ Service      │  │ Modular Architecture (omar_core.module)  │
│ Registry     │  │ Module ABC · ModuleMetadata ·            │
│ (registry.py)│  │ DependencySpec · ModuleContext           │
└──────┬───────┘  │ (the isolation boundary)                │
       │          └──────────────────────────────────────────┘
       ▼
┌───────────────────────────────────────┐
│ Cross-cutting: EventBus (events.py)   │
│ Config (config.py) · Health (health)  │
│ Logging (logging.py) · Errors         │
│ (errors.py) · Versioning · Redaction  │
└───────────────────────────────────────┘
```

Responsibilities — not forced one-way dependencies. Import layering is
strict and acyclic:

```
errors → versioning → redaction → lifecycle → events → logging → health
  → config → module → registry → dependencies → context → manager → engine
```

No component imports a later layer (enforced by construction; the
package imports cleanly with no cycles).

## 2. Central Core Engine (`omar_core.engine.CoreEngine`)

Owns one instance of everything (no global mutable state):

- **Initialization/bootstrap** — `CoreEngine(config)` builds `Config`
  (JSON file → `OMAR_*` env → overrides, deep-frozen), configures
  `omar_core` logging, and constructs the `EventBus`,
  `ServiceRegistry`, `ModuleManager` (which embeds the
  `DependencyManager`).
- **Controlled startup** — `start()`:
  1. Validates state (`CREATED|STOPPED|FAILED → INITIALIZING`;
     idempotent no-op while `RUNNING|DEGRADED`; rejects reentrancy).
  2. Computes a strict resolution plan — cycles, missing required
     dependencies and version conflicts raise **before any module is
     touched**.
  3. Initializes modules in plan order (manager), each with
     just-in-time runtime dependency validation.
  4. Ends `RUNNING` (all active) or `DEGRADED` (optional failures),
     or `FAILED` after rolling back a critical failure.
- **Safe shutdown** — `stop()` walks modules in reverse start order,
  aggregates per-module failures, always reaches `STOPPED`, then raises
  `CoreShutdownError` if anything failed (state stays consistent; the
  error is never hidden).
- **Recovery** — calling `start()` again from `FAILED`/`STOPPED`
  retries previously failed modules and re-initializes stopped ones.
- **Health** — `health()` returns a `HealthReport` with components:
  `core`, one per `module.<id>`, `modules`, `services`, `dependencies`.
- **Diagnostics** — `diagnostics()` returns a redacted structured
  snapshot: state, timings, plan, module/service/event stats, recent
  errors, core transition history.
- **Events** — `core.created|initializing|started|degraded|failed|
  stopping|stopped` plus everything the manager/registry emit.

## 3. Modular architecture (`omar_core.module`)

- `Module` ABC — hooks: `initialize(context)` (required),
  `activate()`, `suspend(reason)`, `resume()`, `shutdown(reason)`,
  `health()`. Hooks must be re-entrant (the manager may re-initialize
  the same instance after STOPPED/FAILED).
- `ModuleMetadata` — immutable, validated: dotted-lowercase `id`,
  SemVer `version`, `api_version` constraint (checked against
  `CoreEngine.API_VERSION`), `critical` flag, `dependencies`,
  `capabilities`, `tags`. Limits enforced (512 deps, 256 caps, …).
- `DependencySpec(name, kind="module"|"service", version, required,
  reason)` — validated at construction.
- `ModuleContext` — the **only** surface a module sees: service
  resolution/registration (ownership forced to the module), events,
  read-only config subtree, logger, and read-only views of other
  modules (`module_state`, `module_info` — never instances). No
  engine, registry or manager references are exposed.
- `ModuleInfo` — safe snapshot (metadata + state + error) for
  cross-module visibility and diagnostics.

## 4. Service Registry (`omar_core.registry`)

See [service-registry.md](service-registry.md). Summary: lazy
singleton/scoped/transient lifetimes, interface validation, duplicate
protection, `core.*` reserved names, ownership-based teardown, safe
removal (unregister first, dispose second, errors reported), scopes
opened per module.

## 5. Module Manager (`omar_core.manager`)

- **Discovery** — `discover("pkg")` imports the package with
  `pkgutil`/`importlib` and registers every concrete `Module` subclass
  *defined inside it* (imported re-exports and abstract classes are
  skipped; deterministic order).
- **Registration** — validates metadata (including core API
  compatibility), rejects duplicates, enforces `core.max_modules`,
  adds the dependency-graph node (cycles rejected with rollback).
- **Startup** — strict plan → per-module: `INITIALIZING` → open
  service scope → runtime dependency validation → `initialize()` →
  `activate()` → `ACTIVE`.
- **Failure isolation** — an exception in an optional module marks it
  `FAILED` (with cleanup of its services/scope), fails its *required*
  dependents transitively with an explained `DependencyError`, and
  continues with unrelated modules. If a **critical** module fails —
  or a critical module cannot start because a dependency failed —
  everything started so far is rolled back and
  `ModuleInitializationError` is raised.
- **Shutdown** — reverse start order; one module's shutdown failure
  never blocks the others; failures aggregated into
  `ModuleShutdownError` after all modules reached terminal states.
- **History** — every transition recorded (`history(module_id)`),
  plus events `module.<state>`.

## 6. Dependency Manager (`omar_core.dependencies`)

See [dependency-management.md](dependency-management.md). Summary:
node/edge graph, cycle detection before initialization (with rollback
on registration), deterministic Kahn topological order (min-heap by
id), SemVer constraints, required/optional semantics, service-gap
warnings (authoritative check at module init), transitive required
dependent computation for failure propagation, plan change detection.

## 7. Integration flow of one `engine.start()`

```
engine.start()
 ├─ state: CREATED → INITIALIZING            (asserted transition)
 ├─ DependencyManager.resolve(strict=True)
 │    ├─ require_acyclic()                   → CircularDependencyError
 │    ├─ version checks                      → VersionConflictError
 │    └─ missing required module deps        → MissingDependencyError
 │         (all raised BEFORE any module runs)
 ├─ ModuleManager.start()
 │    └─ for mid in plan.order:
 │         ├─ validate runtime deps (modules ACTIVE, services present)
 │         ├─ module.initialize(context)     ─┐
 │         ├─ module.activate()              ─┴→ ACTIVE + event
 │         └─ on exception:
 │              ├─ cleanup services/scope → FAILED + event
 │              ├─ propagate to required dependents (transitive)
 │              ├─ critical? rollback started modules + raise
 │              └─ else continue (engine will be DEGRADED)
 └─ state: INITIALIZING → RUNNING | DEGRADED | FAILED
```

`engine.stop()` mirrors this in reverse with aggregated errors.

## 8. Cross-cutting infrastructure

- **Events** (`EventBus`) — synchronous, topic strings with `*`
  wildcards, subscription-order delivery, immutable payloads,
  handler-error isolation (failures counted, never propagated),
  per-topic handler limits.
- **Configuration** (`Config`) — JSON → env (`OMAR_*`, `__` nesting)
  → overrides; deep-frozen (`FrozenDict`); per-module subtrees via
  `module_config()`; `as_dict(redacted=True)` masks secrets.
- **Health** — `HealthStatus` roll-up: a failed *optional* module
  means the report is `DEGRADED` (the core survived); only a `FAILED`
  core reports `FAILED`. Individual components keep exact statuses.
- **Errors** — one hierarchy (`OmarError`) with stable `code` and
  structured `context` (incl. human `explanation` for dependency
  failures). The engine wraps startup/shutdown failures in
  `CoreInitializationError`/`CoreShutdownError` preserving
  `cause`, `cause_code` and `cause_context`.
- **Redaction** — `redact()` masks secret-looking keys everywhere
  diagnostics, health or config leave the core.
- **Logging** — everything logs under `omar_core.*`; the engine
  configures level from `core.log_level` exactly once.

## 9. Extension model for future subsystems

A future subsystem ships as a package of `Module` subclasses:

1. Define `ModuleMetadata` (id, version, `api_version=">=1.0,<2.0"`,
   dependencies, capabilities).
2. Interact only through `ModuleContext` (services + events).
3. Register explicitly (`engine.register_module`) or via
   `engine.discover("your.package")`.
4. The core validates, orders, isolates and shuts it down — no core
   changes required.

Reserved: names starting `core.` are owned by the engine; future
external plugins get no automatic access to internal services — they
receive only what the wiring explicitly registers and exposes.
