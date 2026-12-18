# Module Development Guide

How to build a subsystem module for AI OMAR Ω. Everything shown here
matches the implemented contract in `omar_core.module`.

## 1. Minimal module

```python
from omar_core import Module, ModuleMetadata

class MarketData(Module):
    metadata = ModuleMetadata(
        id="market.data",            # dotted lowercase identifier
        name="Market Data",
        version="1.0.0",             # SemVer
        api_version=">=1.0,<2.0",    # core API compatibility
        description="Ingests and normalises market feeds.",
        capabilities=("market:ingest", "market:history"),
        tags=("research",),
    )

    def initialize(self, context) -> None:
        self.context = context
        context.register("market.feed", dict)   # provides a service
        self.log = context.log

    def activate(self) -> None:
        self.log.info("market data serving")

    def shutdown(self, reason: str) -> None:
        # release anything the registry does not own for you
        pass
```

Register it:

```python
engine.register_module(MarketData)       # class or instance
# or discover a whole package:
engine.discover("my_subsystem")
```

## 2. Metadata rules (validated at registration)

| Field | Rule |
|---|---|
| `id` | `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$`, ≤ 128 chars |
| `name` | non-empty, ≤ 256 chars |
| `version` | SemVer (`1`, `1.2`, `1.2.3`, `1.0.0-rc.1+build`) |
| `api_version` | constraint (`>=1.0,<2.0`) that must include the running core (`1.0.0`) — else `IncompatibleModuleError` |
| `dependencies` | ≤ 512 `DependencySpec`, no duplicates, no self-deps |
| `capabilities` | `namespace[.path][:action]`, lowercase, unique, ≤ 256 |
| `tags` | non-empty strings, ≤ 64 |
| `critical` | `True` = core aborts startup and rolls back if this module fails |

Invalid metadata raises `ModuleValidationError` **before** anything is
registered — the catalogue stays clean.

## 3. Declaring dependencies

```python
from omar_core import DependencySpec

metadata = ModuleMetadata(
    id="risk.checks",
    name="Risk Checks",
    version="1.0.0",
    dependencies=(
        DependencySpec("research.engine"),                       # module, required
        DependencySpec("research.model", kind="service"),        # service, required
        DependencySpec("ui.shell", required=False),              # optional
        DependencySpec("data.provider", version=">=1.2.0,<2.0"), # versioned
        DependencySpec("market.data", reason="needs tick history"),
    ),
)
```

Semantics:

- **Required module deps** order initialization (provider first) and
  participate in failure propagation: if the provider fails, this
  module (and its dependents) are failed with an explanation.
- **Optional deps** (`required=False`) never fail the plan and never
  receive failure propagation; use `context.try_resolve` /
  `context.module_info` to interact defensively.
- **Service deps** are validated *just before* `initialize()` — the
  provider module must already have registered the service (declare a
  module dependency on the provider to guarantee ordering).
- **Version constraints** are checked against the provider's actual
  registered version (`VersionConflictError` on mismatch).

Cycles are impossible to ship: they are rejected at registration and
re-checked before every startup.

## 4. The ModuleContext API

`initialize(context)` receives the module's context — the *only*
gateway to the core:

```python
def initialize(self, context):
    # -- identity -------------------------------------------------
    context.module_id          # "risk.checks"
    context.metadata           # your own ModuleMetadata
    context.core_version       # "1.0.0"
    context.log                # logger under omar_core.module.<id>

    # -- configuration (read-only subtree modules["risk.checks"]) --
    tier = context.config.get("tier", "standard")

    # -- services -------------------------------------------------
    context.register("risk.limits", factory,
                     lifetime=ServiceLifetime.SCOPED,   # or SINGLETON/TRANSIENT
                     interface=LimitsProtocol,          # instance must pass
                     depends_on=("data.feed",),
                     metadata={"owner_team": "risk"})
    feed = context.resolve("data.feed")       # raises if missing/failed
    maybe = context.try_resolve("data.maybe") # None instead of raising
    context.has_service("data.feed")

    # -- events ---------------------------------------------------
    unsub = context.subscribe("data.updated", handler)
    context.emit("risk.recomputed", {"var": 0.05})

    # -- read-only module views -----------------------------------
    context.module_state("research.engine")   # ModuleState | None
    context.module_info("research.engine")    # ModuleInfo | None (no instance!)
```

Rules enforced by the boundary:

- Services registered through the context are **owned** by the module
  and removed automatically when it stops/fails.
- `core.*` service names are reserved — a module registering one gets
  `ServiceValidationError`.
- There is no `owner=` parameter: a module cannot register services
  on behalf of others.
- The context exposes **no** `engine`, `registry`, `manager` or
  `events` attributes; other modules are visible only as
  `ModuleInfo` snapshots (metadata + state), never as instances.

## 5. Lifecycle hooks and the re-entry contract

| Hook | Called when | Must |
|---|---|---|
| `initialize(ctx)` | `REGISTERED/STOPPED/FAILED → INITIALIZING` | be **re-entrant**: may run again on the same instance after a stop/restart |
| `activate()` | right before `ACTIVE` | start serving; raising fails the module |
| `suspend(reason)` | `ACTIVE → SUSPENDED` | raising keeps the module `ACTIVE` (state changes only on success) |
| `resume()` | `SUSPENDED → ACTIVE` | same rule |
| `shutdown(reason)` | `→ STOPPING → STOPPED` (or `FAILED` on error) | release resources; raising records a shutdown failure but never blocks other modules |
| `health()` | when the engine builds a health report | return `ModuleHealth`; raising downgrades your component to `DEGRADED` |

Cleanup the core performs for you on stop/failure: disposes your
service scope (calls `close()`/`shutdown()` on scoped instances) and
removes every service you own (calling its cleanup hook).

## 6. Failure handling rules

- Raise from `initialize`/`activate` to fail the module. The error is
  recorded (`module_info(...).error`), cleaned up, emitted
  (`module.failed`) and — for optional modules — isolated.
- Do **not** catch-and-swallow if the module cannot function: a
  silently broken module is worse than an isolated failure.
- A `critical=True` module failing aborts the whole startup with
  `CoreInitializationError` and rolls back everything already started.
- Error messages become part of structured diagnostics — keep them
  factual and free of secrets (diagnostics redact config, not your
  strings).

## 7. Testing your module

```python
from omar_core import CoreEngine

def test_market_data_starts():
    engine = CoreEngine({"core": {"log_level": "CRITICAL"}})
    engine.register_module(MarketData)
    engine.start()
    assert engine.module_state("market.data").value == "ACTIVE"
    assert engine.has_service("market.feed")
    engine.stop()
    assert engine.module_state("market.data").value == "STOPPED"
```

See [testing.md](testing.md) for fixtures and failure injection.

## 8. Checklist before shipping a subsystem

- [ ] Metadata valid; `api_version` range includes `1.0`
- [ ] Required deps declared (module dep on every provider you
      resolve services from)
- [ ] `initialize` re-entrant; `shutdown` idempotent-safe
- [ ] Services registered with `interface=` where a contract exists
- [ ] No `core.*` service names; no cross-module instance access
- [ ] Health reported via `health()` if the module can degrade
- [ ] Unit tests + one engine-level start/stop test
