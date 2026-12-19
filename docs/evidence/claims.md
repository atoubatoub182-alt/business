# Claim Data Model & Verification States

`ClaimRecord` — structured assertion with human text rendering:

```
claim_id, text, category (7), subject, predicate,
value (decimal STRING | None), units, currency,
period_start / period_end, created_at, evaluated_at,
supporting_ids, contradicting_ids, confidence (summary dict),
verification_status, dependencies (claim ids),
derivation_method (deterministic | ai_extraction | user_assertion |
                   system_derived), version, history[], extraction{}
```

`value` is a **string** to preserve Decimal precision through JSON;
`value_decimal` parses on demand. `value=None` means "no value
asserted" — never 0.

Structured examples (data-model, not facts):

- `subject=equity:NASDAQ:AAPL, predicate=revenue_growth, value=0.05,
  period=FY2025`
- `subject=inflation:EA, predicate=indicator_revised, value=2.5`
- `subject=equity:NASDAQ:AAPL, predicate=reported_by, value=sec_edgar`
- `category=comparative, predicate=provider_value_divergence`

## The 11 verification states

| State | Meaning |
|-------|---------|
| `VERIFIED` | authoritative primary evidence, integrity ok, no unresolved contradictions, not stale, not model-only |
| `STRONGLY_SUPPORTED` | ≥2 supports with established pairwise independence |
| `SUPPORTED` | ≥1 admissible support, no contradiction |
| `PARTIALLY_SUPPORTED` | support exists but scope/period gaps |
| `DISPUTED` | support **and** unresolved contradiction |
| `CONTRADICTED` | contradiction(s), zero support |
| `UNVERIFIED` | never assessed (default) |
| `INSUFFICIENT_EVIDENCE` | assessed; no admissible supporting evidence |
| `OUTDATED` | every candidate expired before `as_of` |
| `INVALID_EVIDENCE` | every candidate failed integrity |
| `NOT_APPLICABLE` | no considered evidence addresses the subject |

## Transition rules

`check_transition(current, new)` enforces
`types.STATUS_TRANSITIONS`:

- `UNVERIFIED` → anything (first assessment);
- `NOT_APPLICABLE` → only back to `UNVERIFIED`;
- `INVALID_EVIDENCE` → recovery paths only (no jump to `VERIFIED`);
- `VERIFIED` may regress to `DISPUTED`/`CONTRADICTED`/`OUTDATED`/
  `INVALID_EVIDENCE`/`NOT_APPLICABLE` on new evidence — but never
  directly to `INSUFFICIENT_EVIDENCE`;
- every other edge is explicit in the table — anything else raises
  `ClaimTransitionError`.

## History

Each `apply_assessment` appends
`{version, status, previous, at, assessment_id, supporting,
contradicting}` to `claim.history` and bumps `version`; the row write
happens **before** `claim.assessed`/`claim.status_changed`/
`claim.verified`/`claim.disputed` events fire.

## AI extractions

Claims created via `AiEvidenceBridge` carry `derivation_method =
ai_extraction` and an `extraction` block: provider/model ids, prompt
version, execution time, input evidence ids, validation result,
`reviewed=false` until `ClaimRegistry.mark_reviewed` records a
reviewer.
