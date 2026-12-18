# AI OMAR Ω — Universal Financial Intelligence Platform

**Core Architecture (Phase 1.1) — implemented, integrated and tested.**

`omar_core` is the foundational runtime every future AI OMAR Ω subsystem
builds on: financial research engines, multi-agent AI systems, market
intelligence, quantitative research, portfolio and risk engines, paper
trading, background workers and user-facing applications.

The core is **standard-library only** (Python ≥ 3.10, no runtime
dependencies) and consists of five integrated components:

| Component | Module | Responsibility |
|---|---|---|
| Central Core Engine | `omar_core.engine` | Bootstrap, lifecycle, coordination, health, diagnostics |
| Modular Architecture | `omar_core.module` | Module contracts, metadata, context (isolation boundary) |
| Service Registry | `omar_core.registry` | Registration, resolution, lifetimes, ownership, validation |
| Module Manager | `omar_core.manager` | Discovery, lifecycle orchestration, failure isolation, history |
| Dependency Manager | `omar_core.dependencies` | Graphs, deterministic plans, cycles, versions, propagation |

## Quick start

```python
from omar_core import CoreEngine, Module, ModuleMetadata, DependencySpec

class DataProvider(Module):
    metadata = ModuleMetadata(
        id="data.provider",
        name="Data Provider",
        version="1.0.0",
        capabilities=("data:ingest",),
    )

    def initialize(self, context):
        self.context = context
        context.register("data.feed", dict)          # singleton service

class ResearchEngine(Module):
    metadata = ModuleMetadata(
        id="research.engine",
        name="Research Engine",
        version="1.0.0",
        dependencies=(
            DependencySpec("data.provider"),                  # module dep
            DependencySpec("data.feed", kind="service"),      # service dep
        ),
    )

    def initialize(self, context):
        self.feed = context.resolve("data.feed")

engine = CoreEngine({"core": {"log_level": "INFO"}})
engine.register_module(DataProvider)
engine.register_module(ResearchEngine)

health = engine.start()        # validates plan, inits in dependency order
print(engine.state, health.status)
engine.suspend_module("research.engine", "maintenance")
engine.resume_module("research.engine")
engine.stop()                  # reverse-order, aggregated failures
```

## Run the tests

```bash
pip install pytest          # test-only dependency
python -m pytest tests/ -q  # 435 tests
python -m pytest tests/ -q -s   # includes performance measurements
```

## Documentation

| Guide | Contents |
|---|---|
| [docs/core-architecture.md](docs/core-architecture.md) | Architecture overview, component diagram, integration flow |
| [docs/module-development-guide.md](docs/module-development-guide.md) | Writing modules: metadata, hooks, context API, isolation rules |
| [docs/service-registry.md](docs/service-registry.md) | Registration, lifetimes, ownership, validation, removal |
| [docs/dependency-management.md](docs/dependency-management.md) | Dependency specs, resolution plans, errors, determinism |
| [docs/lifecycle.md](docs/lifecycle.md) | Module and core state machines, valid transitions |
| [docs/integration-examples.md](docs/integration-examples.md) | Runnable end-to-end examples |
| [docs/testing.md](docs/testing.md) | Test layout, how to run, failure injection, performance results |

## Design principles

- **Explicit lifecycle** — every state change is validated; invalid
  transitions raise, never silently pass.
- **Failure isolation** — an optional module failure never crashes
  unrelated modules; critical failures roll back safely.
- **No hidden global state** — each `CoreEngine` owns its registry,
  event bus, config and manager.
- **Deterministic** — dependency plans are stable across runs and
  insertion orders; shutdown is reverse-start order.
- **Secure by default** — metadata validation, reserved service
  namespaces, resource limits, secret redaction in all diagnostics.
