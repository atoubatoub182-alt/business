# Integration Examples

Runnable examples matching the implemented API. Copy them into a file
and run with `python example.py` from the repository root (or adapt
the snippets in tests — every example mirrors a tested path).

## 1. Two-module engine (services + ordering)

```python
from omar_core import CoreEngine, Module, ModuleMetadata, DependencySpec

class Clock(Module):
    metadata = ModuleMetadata(id="infra.clock", name="Clock", version="1.0.0")

    def initialize(self, context):
        import time
        context.register("infra.time", lambda: {"now": time.time()})

class Scheduler(Module):
    metadata = ModuleMetadata(
        id="infra.scheduler",
        name="Scheduler",
        version="1.0.0",
        dependencies=(
            DependencySpec("infra.clock"),
            DependencySpec("infra.time", kind="service"),
        ),
    )

    def initialize(self, context):
        self.time = context.resolve("infra.time")

engine = CoreEngine({"core": {"log_level": "INFO"}})
engine.register_module(Clock)
engine.register_module(Scheduler)
print(engine.start().status)      # HealthStatus.OK
print(engine.plan().order)        # ('infra.clock', 'infra.scheduler')
engine.stop()
```

## 2. Package discovery

```python
engine = CoreEngine()
engine.discover("my_subsystem")   # imports pkg, finds Module subclasses
engine.start()
...
engine.stop()
```

Discovery uses `pkgutil.iter_modules` + `importlib` (no dynamic code
execution): abstract classes and imported re-exports are skipped,
instantiation order is deterministic (sorted by module id).

## 3. Failure isolation (optional vs critical)

```python
class Flaky(Module):
    metadata = ModuleMetadata(id="opt.flaky", name="Flaky", version="1.0.0")
    def initialize(self, context):
        raise RuntimeError("boom")

class Worker(Module):
    metadata = ModuleMetadata(id="opt.worker", name="Worker", version="1.0.0")
    def initialize(self, context):
        context.register("work.queue", list)

engine = CoreEngine({"core": {"log_level": "CRITICAL"}})
engine.register_module(Flaky)
engine.register_module(Worker)
report = engine.start()
assert engine.state.value == "DEGRADED"          # core survives
assert engine.module_state("opt.worker").value == "ACTIVE"
assert "boom" in engine.module_info("opt.flaky").error
engine.stop()
```

Flip `critical=True` on `Flaky` and `start()` raises
`CoreInitializationError` with the engine in `FAILED`, everything
rolled back — then fix the module and call `start()` again to recover.

## 4. Failure propagation across a chain

```python
# base (fails) → mid (required dep) → leaf (required dep); side unrelated
# engine.start() ends DEGRADED with:
#   base, mid, leaf = FAILED   (each error explains the culprit)
#   side                = ACTIVE
```

Tested in `tests/test_integration.py::test_failure_injection_matrix`.

## 5. Scoped vs singleton services across modules

```python
def provider_init(inst, ctx):
    ctx.register("shared.ledger", dict)                       # singleton
    ctx.register("shared.pool", list, lifetime=ServiceLifetime.SCOPED)

def consumer_init(inst, ctx):
    assert ctx.resolve("shared.ledger") is ctx.resolve("shared.ledger")
    mine = ctx.resolve("shared.pool")     # one instance per module scope
```

After `engine.stop()`: no services left, `registry.stats()["scopes"] == 0`.

## 6. Events across modules

```python
def producer_init(inst, ctx):
    ctx.subscribe("ui.command", lambda e: ctx.log.info("got %s", e.payload))

def producer_activate(inst):
    inst.context.emit("ui.command", {"cmd": "rebalance"})
```

Topics support wildcards (`"ui.*"`); handler exceptions are isolated
(counted in `engine.events.stats`, never raised at the emitter).

## 7. Suspend / resume at runtime

```python
engine.suspend_module("research.engine", "rebalancing")
assert engine.module_state("research.engine").value == "SUSPENDED"
assert engine.has_service("data.feed")     # suspended modules keep services
engine.resume_module("research.engine")
```

## 8. Health & diagnostics snapshot

```python
report = engine.health()
for component in report.components:
    print(component.name, component.status.value, component.message)

diag = engine.diagnostics()     # config is redacted here
print(diag["state"], diag["plan"], diag["timings_ms"])
```

## 9. Late module registration

```python
engine.start()                       # RUNNING
engine.register_module(MyNewModule)  # stays REGISTERED
engine.start_module("my.new.module") # initializes just this one
```

## 10. Config layering

```python
# config.json:  {"core": {"log_level": "INFO"}, "modules": {"market.data": {"tier": "gold"}}}
# environment:  OMAR_CORE__LOG_LEVEL=DEBUG   OMAR_MODULES__MARKET_DATA__TIER=...
engine = CoreEngine(Config.load(path="config.json", env=True,
                                overrides={"core": {"log_level": "WARNING"}}))
# module sees only its subtree:
#   context.config["tier"] == "gold"
```
