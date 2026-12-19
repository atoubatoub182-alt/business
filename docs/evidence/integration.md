# CoreEngine Integration

## Registration order

```python
from omar_core import CoreEngine
from omar_data import DataInfrastructureModule
from omar_evidence import EvidenceTruthModule

engine = CoreEngine({"modules": {
    "data.infrastructure": {"database": {"path": "data/x.sqlite3"}, …},
    "evidence.truth": { … config … },
}})
engine.register_module(DataInfrastructureModule())   # required first
engine.register_module(EvidenceTruthModule())
health = engine.start()
```

`EvidenceTruthModule.metadata` declares
`data.infrastructure` as a **required module dependency** — starting
without it fails the dependency plan (tested); `events`, `config`,
`ai.inference` are optional services.

## Configuration (`modules["evidence.truth"]`)

```json
{
  "namespace": "evidence",
  "policy": {
    "confidence": {"min_dimensions": 3, "weights": {"claim_support": 0.2}},
    "verification": {"stale_after_days": 30,
                     "verified_requires_authoritative": true,
                     "value_tolerance": 0.0001},
    "evidence": {"max_payload_bytes": 262144,
                 "max_graph_depth": 6,
                 "max_graph_nodes": 500}
  },
  "ai": {"enabled": false, "provider_id": "", "model_id": "",
         "prompt_version": "extract-v1"}
}
```

All keys optional; defaults are the documented policy values.
`ai.enabled=true` binds `ai.inference` defensively — if the response
shape has no text field, binding fails quietly and the bridge stays
unavailable (deterministic operation unaffected).

## Lifecycle hooks

| Hook | Behaviour |
|------|-----------|
| `initialize(context)` | resolve `data.repository`, build store/policies/services, register 15 services (re-entrant) |
| `activate()` | emit `evidence.module.activated` |
| `suspend/resume/shutdown` | emit module lifecycle events |
| `health()` | OK with counts (evidence/claims/sources/edges/assessments/open conflicts), policy versions, `audit_available`, `ai_available`; FAILED before init; DEGRADED if inspection raises (health never throws) |

## Events

`evidence.module.activated|suspended|resumed|stopped`,
`evidence.recorded|updated|invalidated|revised`,
`evidence.graph_updated`,
`claim.created|assessed|status_changed|verified|disputed|updated`,
`conflict.detected|explained|resolved|updated`,
`source.registered|reliability_updated|dependency_declared|
independence_declared`.

Payloads are JSON-safe dicts with ids/statuses/correlation ids —
never payload bodies. Event publication failures increment
`event_failures` in the monitor and never touch committed data.

## Convenience API on the module instance

```python
mod.record_evidence(**kwargs)     # registry + monitor + audit
mod.verify_claim(claim, **kwargs) # verifier + monitor + audit
mod.status_report()               # counts, claims_by_status, monitor,
                                  # policies, ai/audit availability
mod.evidence / .claims / .verifier / .sources / .reliability /
.mod.dependencies / .conflicts / .resolver / .graph / .temporal /
.mod.monitor / .bridge / .policies
```

## Coexistence

- with `omar_acquire`: evidence links acquired records via
  `acquisition_ref` (integration test runs a real acquisition job then
  records evidence from its output);
- with `omar_ai`: only used when explicitly enabled in config —
  never assumed;
- with `omar_data`: single database, single audit log, single page
  limit regime.
