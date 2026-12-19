# Explainable Confidence Assessment

`ConfidenceAssessmentService.assess(context) → ConfidenceAssessment`

## The dimensions (never collapsed silently)

| Dimension | Source |
|-----------|--------|
| `source_reliability` | mean of assessed source reliability values (unknowns excluded) |
| `evidence_integrity` | share of considered evidence with valid hashes |
| `directness` | share of supports from primary sources |
| `freshness` | newest support age vs `stale_after_days` (30d) |
| `claim_support` | 1 support → 0.5, ≥2 → 1.0, none → 0.0 |
| `independent_corroboration` | established-independent pairs / total (None if none assessed) |
| `contradiction_severity` | none → 1.0; all resolved → 0.8; unresolved low/med/high → 0.4/0.25/0.0 |
| `temporal_relevance` | share of supports matching the claim's period |
| `overall` | policy-weighted mean over **assessed** dimensions only |

Every dimension carries `{value, basis, excluded_evidence}` — the
`basis` explains what was counted.

## Policy (versioned, documented)

```python
ConfidencePolicy(
    version="1.0",
    weights={claim_support: 0.18, source_reliability: 0.16,
             evidence_integrity: 0.14, independent_corroboration: 0.14,
             directness: 0.10, freshness: 0.10,
             contradiction_severity: 0.10, temporal_relevance: 0.08},
    min_dimensions=3, round_digits=2)
```

- `None` dimensions are **excluded and weights renormalised** —
  missing evidence never scores 0 or 1.0;
- below `min_dimensions` the overall is `None` (withheld) with an
  assumption note;
- custom versions register via `EvidencePolicyRegistry` and are
  selected per-assessment (`policy_version` recorded).

## Degradation guarantees (tests)

- shared-upstream sources → lower overall + explicit assumption
  "copies are not counted as independent confirmation";
- unresolved high-severity conflict → `contradiction_severity = 0`;
- stale support → freshness 0.1 + assumption;
- model-only support → assumption recorded (and status capped by the
  verifier regardless of score).

Confidence **never** assigns status — statuses come from the
deterministic rules in `verification.md`; confidence explains.
