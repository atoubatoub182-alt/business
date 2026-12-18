# Testing Instructions

## Running the suite

```bash
pip install pytest                # test-only dependency (core itself is stdlib-only)
python -m pytest tests/ -q        # full suite
python -m pytest tests/ -q -s     # includes printed performance measurements
python -m pytest tests/test_registry.py -q           # one area
python -m pytest tests/ -k "critical or recovery" -q  # keyword filter
```

No network, no fixtures on disk (except `tests/sample_pkg/` for
discovery), no timing-sensitive sleeps. The suite is deterministic.

## Layout

| File | Covers |
|---|---|
| `tests/conftest.py` | `engine_factory` fixture; `scripted_module()` / `failing_module()` module builders with hook call logs |
| `tests/sample_pkg/` | discovery fixture package (2 modules, 1 abstract, noise classes) |
| `test_versioning.py` | SemVer parsing/ordering/pre-release, constraints (`>=`, `~=`, `*`, …) |
| `test_lifecycle.py` | full transition matrices, invalid transitions, history records |
| `test_events.py` | delivery, wildcards, ordering, handler-error isolation, limits |
| `test_config.py` | freezing, deep merge, JSON/env layering, dotted access, redaction, health roll-up |
| `test_registry.py` | lifetimes, duplicates, interfaces, factory failures, cycles, scopes, removal/ownership, concurrency |
| `test_dependencies.py` | graph construction, cycles (incl. rollback), determinism, missing/conflict/optional, propagation, plan diffing, explanations |
| `test_module_contracts.py` | metadata/spec validation, API compatibility, ModuleInfo, Module ABC |
| `test_manager.py` | registration, discovery, lifecycle hooks, ordering, failure isolation, critical rollback, shutdown aggregation, cleanup failures, start_module, views |
| `test_engine.py` | start/stop idempotency, degraded vs failed, recovery, reentrancy guards, health/diagnostics, config & event integration |
| `test_integration.py` | end-to-end research-engine graph, propagation matrix, scoped/singleton sharing, duplicate services, late registration, determinism across engines |
| `test_security.py` | unsafe ids/names, reserved `core.*`, resource limits, secret redaction, no dynamic execution, isolation boundaries |
| `test_performance.py` | loose-threshold regression guards with printed measurements |

**435 tests**, all passing on Python 3.11.

## Failure-injection patterns

Build a module that fails at a chosen point:

```python
from conftest import failing_module, scripted_module

engine.register_module(failing_module("opt.bad", when="initialize",
                                      message="boom", critical=False))
engine.register_module(failing_module("opt.crit", critical=True))
```

Or script any hook:

```python
def on_shutdown(inst, reason):
    raise RuntimeError("shutdown exploded")

engine.register_module(scripted_module("mod.x", on_shutdown=on_shutdown))
```

`scripted_module(...).calls` records every hook invocation as
`(hook, module_id, *args)` — assert exact hook order/counts (see
`test_manager.py::test_full_lifecycle_hook_order`).

## Assertions you will need

```python
from omar_core import CoreState, ModuleState, HealthStatus

engine.state is CoreState.DEGRADED
engine.module_state("mod.a") is ModuleState.FAILED
"boom" in engine.module_info("mod.a").error
engine.plan().order == ("provider", "consumer")
engine.events.stats["handler_errors"] == 0
engine.registry.stats()["scopes"] == 0      # no scope leaks after stop
```

Structured errors carry machine-readable context:

```python
with pytest.raises(CoreInitializationError) as exc:
    engine.start()
exc.value.code == "CORE_INITIALIZATION_FAILED"
exc.value.context["cause_code"] == "MODULE_INITIALIZATION_FAILED"
exc.value.context["cause_context"]["module"] == "mod.crit"
```

## Performance measurements (recorded 2026-12-18, Python 3.11 sandbox)

| Scenario | Measurement | Threshold in test |
|---|---|---|
| 300-module startup | **11.9 ms** | < 2000 ms |
| 300-module shutdown | **5.7 ms** | < 2000 ms |
| 50-module restart cycle | **2.3 ms** | < 1000 ms |
| 10 000 singleton resolves | **10.8 ms** | < 500 ms |
| 5 000 service registrations | **39.9 ms** | < 3000 ms |
| 1000-node plan (first resolve) | **2.3 ms** | < 500 ms |
| 100 × 1000-node plan resolutions | **258 ms** | < 1000 ms |
| Cycle detection, 1000 nodes | **1.5 ms** | < 500 ms |
| 500-node build+plan (incl. per-add cycle check) | **~158 ms** | < 1000 ms |
| 1000 emits × 10 handlers | **2.8 ms** | < 2000 ms |

Notes:

- Registration performs an eager cycle check per node (O(n) each,
  O(n²) overall) — chosen for immediate feedback; startup and
  resolution are linear and dominate real workloads.
- Thresholds are deliberately loose (10–100× headroom) so they catch
  algorithmic regressions without flaking on slow machines.

## Writing new tests

1. Use `engine_factory` — it tears down running engines after the test.
2. Give modules unique dotted ids per test (registration is per-engine
   anyway, but clarity helps).
3. Prefer asserting on structured context (`exc.value.context`) over
   message strings.
4. Never weaken an existing assertion to make a change pass; fix the
   behavior or add a regression test documenting the new contract.
