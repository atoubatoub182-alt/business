# Public API

## Package exports (`import omar_evidence`)

`EvidenceTruthModule`, `SERVICE_IDS`, `__version__ == "1.5.0"` plus
the full registry/engine/model/type/error surface (74 exports, see
`omar_evidence/__init__.py`).

## CoreEngine services

```python
engine.get_service("evidence.registry")      # EvidenceRegistry
engine.get_service("evidence.repository")    # EvidenceStore
engine.get_service("claims.registry")        # ClaimRegistry
engine.get_service("claims.verifier")        # ClaimVerifier
engine.get_service("sources.registry")       # SourceRegistry
engine.get_service("sources.reliability")    # SourceReliabilityService
engine.get_service("sources.dependencies")   # SourceDependencyService
engine.get_service("conflicts.detector")     # ConflictDetector
engine.get_service("conflicts.resolver")     # ConflictResolver
engine.get_service("evidence.graph")         # EvidenceGraph
engine.get_service("evidence.temporal")      # TemporalEvidenceService
engine.get_service("evidence.confidence")    # ConfidenceAssessmentService
engine.get_service("evidence.policy")        # EvidencePolicyRegistry
engine.get_service("evidence.audit")         # EvidenceAuditService
engine.get_service("evidence.monitor")       # EvidenceMonitor
```

## Method surface (essentials)

```python
# Evidence
registry.record(evidence_type, source_id, payload, acquired_at=…,
                published_at=…, subject=…, metric=…, value=…,
                period=…, **meta) -> (EvidenceRecord, written)
registry.revise(id, payload=…, change_summary=…) -> EvidenceRecord
registry.invalidate(id, reason=…) -> EvidenceRecord
registry.verify_integrity(id) -> {status, ok, stored_hash, recomputed}
registry.attach_claim(evidence_id, claim_id) -> EvidenceRecord
registry.get/try_get/list/revisions

# Claims
claims.create(text, category, subject, predicate, value=…, …)
           -> (ClaimRecord, created)
claims.apply_assessment(claim_id, status, supporting_ids,
                        contradicting_ids, confidence, …)
claims.add_dependency / mark_reviewed / list / revisions
check_transition(current, new)   # raises ClaimTransitionError

# Verification
verifier.verify(claim, as_of=…, evidence_ids=…,
                correlation_id=…, persist=True) -> VerificationAssessment

# Sources
sources.register/get/try_get/ids/list/ensure
reliability.observe / evaluate / record_verification_outcome / history
dependencies.declare / declare_independent / shared_upstream /
           assess_pair / assess_group / independence_value / upstream

# Conflicts
detector.detect_for_evidence / detect_claims /
        conflicts_for_subject / conflict_for_claim_evidence / get
resolver.transition / resolve / apply_documented_rule /
           open_conflicts / get

# Temporal
temporal.as_of / snapshot / get_snapshot / revisions /
        revision_chain / historical_assess / changes_between

# Graph
graph.link / edges / traverse / chain_for_claim / integrity_check /
      node_kind / count

# Confidence & policies
confidence.assess(context, policy_version=…) -> ConfidenceAssessment
policies.confidence/verification/evidence(version=None) /
        snapshot() / persist_defaults(store)

# Reporting
report_from_assessment(a) -> VerificationReport
report.as_dict() / .summary() / .missing_sections()

# AI (optional)
bridge.extract_claims(ids, evidence_texts=…) -> ExtractionResult
bridge.explain(assessment, use_ai=False) / questions_for(assessment)
validate_extraction(payload) -> (specs, errors)
```

Errors: `EvidenceError` base → `EvidenceValidationError`,
`EvidenceNotFoundError`, `EvidenceIntegrityError`,
`EvidenceTooLargeError`, `EvidenceUnsafeContentError`,
`EvidenceDependencyError`, `ClaimValidationError`,
`ClaimNotFoundError`, `ClaimTransitionError`,
`SourceNotFoundError`, `SourceValidationError`, `VerificationError`,
`ConflictNotFoundError`, `ConflictStateError`, `GraphError`,
`GraphTraversalError`, `TemporalError`, `PolicyNotFoundError` —
each carries `.code` + `.context`.
