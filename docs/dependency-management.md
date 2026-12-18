# Dependency Management Guide

`omar_core.dependencies.DependencyManager` builds the module
dependency graph and produces the deterministic initialization plan
consumed by the Module Manager.

## 1. Declaring dependencies

Dependencies live in `ModuleMetadata.dependencies` as
`DependencySpec` entries:

```python
DependencySpec(
    name="research.engine",        # target module id or service name
    kind=DependencyKind.MODULE,     # or "service"
    version=">=1.4.0,<2.0.0",      # SemVer constraint (module kind only)
    required=True,                  # False = optional
    reason="produces the factor model",
)
```

Construction validates the name and parses the constraint immediately
(malformed input raises before registration).

## 2. The graph

- Nodes: every registered module (id + version + specs + critical flag).
- Edges: module-kind specs whose target is a registered node —
  both required and optional edges (an existing optional dependency
  still orders initialization; a *missing* one is only a warning).
- Service-kind specs are not ordering edges (services appear while
  providers initialize); they are availability checks.

Registration adds nodes atomically: a node that would close a cycle is
rolled back and rejected with `CircularDependencyError` (cycle path in
`context["cycle"]`, human `explanation` included).

## 3. Resolution: `resolve(...)`

```python
plan = manager.plan()          # via ModuleManager/Engine (strict=True)
plan = dm.resolve(
    module_versions={"lib": "2.5.0"},   # optional external facts
    service_available=lambda n: ...,     # optional availability probe
    strict=True,                         # raise on problems
)
```

Order of checks:

1. **Cycles** — always raised, even with `strict=False` (a cyclic
   plan is unusable).
2. **Missing required module dependencies** → `MissingDependencyError`
   with `chain` (root → … → dependent → missing) and `explanation`.
   Optional missing deps become `missing_optional` + warnings; the
   plan stays `ok`.
3. **Version conflicts** (constraint vs actual node/external version)
   → `VersionConflictError` with `required`, `actual`, `explanation`.
4. **Service gaps** — recorded in `plan.service_gaps` as *warnings*,
   never plan-fatal: providers register services during their own
   initialization, so the authoritative check happens just-in-time in
   the module manager (a gap that survives until the dependent's turn
   fails that module with `MISSING_SERVICE_DEPENDENCY`).

### Determinism

Topological order uses Kahn's algorithm with a min-heap keyed by node
id: the same graph always yields the same plan, regardless of
registration order. This is covered by tests that build identical
graphs in shuffled orders.

### Plan structure

```python
plan.order             # ("data.provider", "research.engine", ...)
plan.edges             # (("research.engine", "data.provider"), ...)
plan.ok                # no missing_required / conflicts
plan.missing_required  # (MissingItem(dependent, spec, chain), ...)
plan.missing_optional
plan.conflicts
plan.service_gaps
plan.warnings
plan.explain()         # multi-line human explanation ("" when ok)
plan.as_dict()         # structured snapshot
plan.signature         # stable fingerprint
plan.diff(other)       # {added, removed, reordered}
```

The manager emits `dependency.plan` on every resolution and
`dependency.changed` when the signature differs from the previous
plan (change detection).

## 4. Failure propagation

```python
dm.dependents("data.provider")                        # transitive, required only
dm.dependents("data.provider", required_only=False)   # include optional edges
dm.dependents("data.provider", transitive=False)      # direct only
```

When a module fails, the manager fails every transitive *required*
dependent with `DependencyError("Required dependency 'x' failed")`.
Optional dependents are untouched. If any affected dependent is
`critical`, startup aborts with `ModuleInitializationError` and rolls
back everything already started.

## 5. Health

```python
dm.health()
# {"nodes": 4, "edges": 3, "cycles": [], "last_plan_ok": True,
#  "last_plan_order": [...]}
dm.as_dict()   # full graph snapshot (nodes + edges)
```

The engine exposes this as the `dependencies` component of every
health report; cycles ⇒ component `FAILED`.

## 6. Error reference

| Error | Code | Trigger |
|---|---|---|
| `CircularDependencyError` | `CIRCULAR_DEPENDENCY` | cycle at registration or before startup (path in context) |
| `MissingDependencyError` | `MISSING_DEPENDENCY` | required module dep unregistered (chain + explanation) |
| `MissingDependencyError` | `MISSING_SERVICE_DEPENDENCY` | required service absent at module init |
| `VersionConflictError` | `VERSION_CONFLICT` | constraint unsatisfied by actual version |
| `DependencyResolutionError` | `DUPLICATE_DEPENDENCY_NODE` + others | duplicate node, self-dep, malformed node input |

All resolution errors carry `context["explanation"]` — a sentence you
can show a user directly.
