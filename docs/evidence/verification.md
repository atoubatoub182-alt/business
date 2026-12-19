# Claim Verification Pipeline

`ClaimVerifier.verify(claim, as_of=…, evidence_ids=…, correlation_id=…)
→ VerificationAssessment`

## The 18 steps

| # | Step | Rule ids |
|---|------|----------|
| 1 | validate claim schema | `step1_claim_validated` |
| 2 | identify subject + period | `step2_subject_period_identified` |
| 3 | retrieve evidence (refs ∪ subject query ∪ bounded fallback) | `step3_evidence_retrieved` |
| 4 | verify integrity (hash recheck + invalidation flag) | `step4_integrity_verified` |
| 5 | verify source identity (unknown → uncertainty note) | `step5_source_identity_checked` |
| 6 | temporal relevance: `published_at`/`acquired_at ≤ as_of`, expiry | `step6_temporal_relevance_checked`, `no_look_ahead` |
| 7 | directness / authority from profiles | `step7_directness_authority_evaluated` |
| 8 | detect supporting evidence (subject+period+value/qualitative) | `step8_support_detected` |
| 9 | domain comparability gate (currency/units/period/basis) | `step9_comparability_checked` |
| 10 | detect contradictions + open conflicts | `step10_contradictions_detected` |
| 11 | shared-upstream grouping | `step11_shared_upstream_grouped` |
| 12 | compare compatible values (relative tolerance) | `step12_values_compared` |
| 13 | identify missing evidence (`needed[]`) | `step13_missing_evidence_identified` |
| 14 | explainable confidence (9 dimensions) | `step14_confidence_assessed` |
| 15 | assign explicit state (ordered rules below) | `step15_state_assigned`, `r*` |
| 16 | persist assessment (before anything else) | — |
| 17 | update claim + graph links + emit events | — |
| 18 | auditable 16-section report | — |

## Ordered status rules (deterministic)

```
r9  no candidates                      → INSUFFICIENT_EVIDENCE
r2  all candidates integrity-bad       → INVALID_EVIDENCE
r3/r6 all expired / none at as_of      → OUTDATED / INSUFFICIENT
r4  subject mismatch everywhere        → NOT_APPLICABLE
r7  contradictions, zero support       → CONTRADICTED
r8  contradictions with support        → DISPUTED
    (resolved/explained conflicts are excluded from r7/r8)
r9  support still zero                 → INSUFFICIENT_EVIDENCE
r10 scope/period gaps present          → PARTIALLY_SUPPORTED
r11 model-origin-only support          → cap at SUPPORTED
r12 no authoritative (official+primary) source → cap at STRONG
r13 independence not established       → blocks VERIFIED
    (satisfied by corroboration ≥2 OR the official primary origin)
r14 stale evidence (and claim is not  → blocks VERIFIED
    historical)
r15 all conditions met                 → VERIFIED
r16 supports ≥2 + corroboration ≥2     → STRONGLY_SUPPORTED
r17 otherwise                          → SUPPORTED
```

## Guarantees

- **A model cannot verify itself** — `model_hypothesis` support
  alone caps at `SUPPORTED` (`r11`), regardless of how many models
  agree.
- **Look-ahead is structural** — evidence published/acquired after
  `as_of` is excluded at step 6 and listed in `excluded[]`.
- **Incomparable values never contradict** — currency/units/period/
  accounting-basis mismatches are excluded with uncertainty notes.
- **Persistence precedes events** — tests subscribe and assert the
  assessment row exists inside the `claim.assessed` handler.
- **Reproducibility** — same claim + same evidence + same `as_of` →
  same `assessment_id` (content hash), verified by tests.

## Output: VerificationAssessment

`assessment_id, claim_id, status, as_of, assessed_at, policy_version,
dimensions, rules_applied, considered_ids, excluded[{evidence_id,
reason}], uncertainty[], needed[], independence{}, conflicts[],
supporting_ids, contradicting_ids, report{…}, correlation_id`.
