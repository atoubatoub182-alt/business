# Architecture

```
CoreEngine
├── DataInfrastructureModule  (data.repository, data.provenance, …)
└── EvidenceTruthModule       (evidence.truth)
    ├── EvidenceStore ──────── 12 tables via RepositoryFactory
    ├── EvidencePolicyRegistry (confidence/verification/evidence policies)
    ├── SourceRegistry → SourceReliabilityService
    │                  → SourceDependencyService
    ├── EvidenceRegistry      (record / revise / invalidate / integrity)
    ├── ClaimRegistry         (create / apply_assessment / transitions)
    ├── DomainValidatorRegistry (6 financial validators)
    ├── ConflictDetector → ConflictResolver
    ├── ConfidenceAssessmentService
    ├── EvidenceGraph         (persistent edges + bounded BFS)
    ├── TemporalEvidenceService (as-of / snapshots / revisions)
    ├── ClaimVerifier         (18-step deterministic pipeline)
    ├── AiEvidenceBridge      (optional — extraction & explanations)
    ├── EvidenceAuditService  (delegates to data.provenance)
    └── EvidenceMonitor       (bounded counters/history)
```

## Service ids (all owned by `evidence.truth`)

`evidence.registry`, `evidence.repository`, `claims.registry`,
`claims.verifier`, `sources.registry`, `sources.reliability`,
`sources.dependencies`, `conflicts.detector`, `conflicts.resolver`,
`evidence.graph`, `evidence.temporal`, `evidence.confidence`,
`evidence.policy`, `evidence.audit`, `evidence.monitor`.

## Event flow (post-persistence only)

```
record_evidence ──▶ [store row durable] ──▶ evidence.recorded
verify(claim)    ──▶ [assessment row] ──▶ [claim row] ──▶ graph links
                                        ──▶ claim.assessed / status_changed
                                        ──▶ claim.verified | claim.disputed
detect conflict  ──▶ [conflict row]    ──▶ conflict.detected
resolve/explain  ──▶ [history append]  ──▶ conflict.resolved | explained
```

A successful verification event is **never** published before the
assessment is durably persisted (test-enforced). Event-handler
exceptions are isolated: committed data is never rolled back.

## Layering rules

1. Persistence **only** through `omar_data` repositories — no second
   database abstraction.
2. Provenance/audit **only** through `data.provenance` — the evidence
   layer wraps, never reimplements.
3. AI is **optional**; `ai.inference` absence changes nothing about
   deterministic verification.
4. Phase 1.4 `omar_acquire` remains the acquisition path; evidence
   links to acquired records via `acquisition_ref` + graph edges
   (see `test_evidence_events.py::test_integration_with_acquisition_module`).
5. Cross-module services resolved with `try_resolve` degrade honestly
   (`audit_available=False` rather than fake success).

## Data flow for one claim

```
ClaimRecord ──▶ ClaimVerifier
                 ├─ candidates: claim refs ∪ subject query ∪ fallback
                 ├─ integrity gate (hash recheck + invalidation flag)
                 ├─ temporal gate (published/acquired ≤ as_of; expiry)
                 ├─ subject/period/currency/units classification
                 ├─ contradiction → ConflictDetector (comparability first)
                 ├─ independence  → SourceDependencyService
                 ├─ confidence    → ConfidenceAssessmentService
                 ├─ status        → ordered documented rules
                 ├─ persist assessment → update claim → graph links
                 └─ emit events → VerificationReport (16 sections)
```
