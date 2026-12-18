# Service Registry Guide

`omar_core.registry.ServiceRegistry` — registration, discovery,
resolution, lifetimes, ownership, validation and removal. One registry
instance exists per `CoreEngine`; modules reach it only through their
`ModuleContext`.

## 1. Registering and resolving

```python
registry.register(
    "data.feed",                # dotted lowercase name, ≤128 chars
    lambda: FeedClient(),       # factory, called lazily on first resolve
    lifetime=ServiceLifetime.SINGLETON,
    owner="core",               # or a module id (forced by the context)
    interface=FeedClient,       # instance must pass isinstance()
    depends_on=("data.auth",),  # resolved first, cycle-checked
    metadata={"tier": "gold"},  # redacted in all diagnostics
    replace=False,              # duplicates raise unless True
)

feed = registry.resolve("data.feed")
registry.try_resolve("data.maybe")   # None instead of raising
registry.has("data.feed")            # registration check
registry.is_available("data.feed")   # registered & not failed
registry.describe("data.feed")       # full redacted descriptor
registry.names(owner="mod.a")        # discovery
```

Creation is **lazy**: factories run on first resolve, so registration
order never matters. Declared `depends_on` entries are resolved first
(recursively, with circular-dependency detection →
`ServiceResolutionError` carrying the cycle path).

## 2. Lifetimes

| Lifetime | Semantics |
|---|---|
| `SINGLETON` (default) | one instance per registry, shared by every resolver; created once (thread-safe), factory failure cached (`FAILED`, subsequent resolves raise without re-running the factory) |
| `SCOPED` | one instance **per scope**; the module manager opens scope `module:<id>` at initialization and disposes it at stop/failure; resolving a scoped service without a scope (or with an unknown scope) raises |
| `TRANSIENT` | a fresh instance on every resolve; failures never poison the entry |

Scopes make per-module state trivial:

```python
context.register("risk.working", list, lifetime=ServiceLifetime.SCOPED)
mine = context.resolve("risk.working")   # my module's instance
```

Two modules resolving the same scoped service get different instances;
singleton services are shared.

## 3. Validation

- **Names** — `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$` (rejected:
  uppercase, leading digits, spaces, path tricks, >128 chars).
- **Reserved namespace** — names starting `core.` may only be
  registered by owner `core`; a module attempting it gets
  `ServiceValidationError` (unauthorised registration protection).
- **Owners** — non-empty owner required (`require_owner=True`).
- **Interfaces** — if `interface` is given, a factory result of the
  wrong type raises `ServiceValidationError`; a poisoned singleton
  stays `FAILED` (no silent bad instances).
- **Limits** — `core.max_services` (default 5000) → `SERVICE_LIMIT`.
- **Duplicates** — second registration raises `DuplicateServiceError`
  with both owners in context; explicit `replace=True` disposes the
  old instance first (deterministic replacement).

## 4. Ownership and teardown

- `owner` records who created the service. Modules register through
  their context, which forces `owner=<module id>`.
- On module stop/failure the manager calls
  `registry.remove_owner(module_id)`; on scope disposal it calls
  `registry.dispose_scope(scope_id)`.
- `remove(name)` is deterministic: the entry is dropped **first**
  (new resolves fail fast), then cleanup hooks (`close()` then
  `shutdown()`) run. A cleanup failure raises `ServiceError`
  (`SERVICE_CLEANUP_FAILED`) *after* removal — the registry is never
  left half-consistent.
- `dispose_scope` never raises; it returns
  `(removed_names, error_messages)` so callers can finish teardown and
  aggregate errors.

## 5. Health and stats

```python
registry.health()   # {name: descriptor} for every service (redacted)
registry.stats()    # totals, by_lifetime, by_owner, resolved/removed/failures
registry.missing_dependencies("svc.a")   # declared deps not yet registered
```

A service whose singleton factory failed shows `state: "FAILED"` in
`health()` and flips the `services` component of the engine health
report to `DEGRADED`.

## 6. Events

The registry emits (via the engine's bus):

- `service.registered` — `{service, owner, lifetime, replaced}`
- `service.removed` — `{service, owner, cleanup_errors}`
- `service.scope_disposed` — `{scope, services}`

## 7. Error reference

| Error | Code | When |
|---|---|---|
| `DuplicateServiceError` | `DUPLICATE_SERVICE` | name taken (no `replace=True`) |
| `ServiceNotFoundError` | `SERVICE_NOT_FOUND` | resolve/remove of unknown name or scope |
| `ServiceResolutionError` | `SERVICE_RESOLUTION_FAILED` | factory failure, circular service deps, scoped service without scope, cached failure |
| `ServiceValidationError` | `SERVICE_VALIDATION_FAILED` | bad name/lifetime/owner/interface, reserved `core.*`, self-dependency |
| `ServiceError` | `SERVICE_LIMIT` / `SERVICE_CLEANUP_FAILED` | resource limits, cleanup failures |
