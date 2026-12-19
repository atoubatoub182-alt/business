# Contradiction & Conflict Engine

## Comparability first — always

`DomainValidatorRegistry.comparability(a, b)` returns
`COMPARABLE | NOT_COMPARABLE | UNKNOWN` with factors and reasons.
**Only `COMPARABLE` pairs can produce conflicts.**

Explained-away disagreements (never conflicts):

| Difference | Result |
|------------|--------|
| currency (USD vs EUR) | not comparable |
| units / scale | not comparable |
| reporting/observation period | not comparable |
| accounting basis (GAAP vs IFRS) | not comparable; basis *unknown* → `UNKNOWN` (also no conflict) |
| adjusted vs unadjusted prices | not comparable |
| interval (1d vs 1m), observation ts | not comparable |
| screening methodology/version | not comparable |
| different evidence types | not comparable |
| identical fingerprint/URL/headline | duplicate — graph edge, not conflict |

## ConflictRecord

```
conflict_id, category (13), severity (low|medium|high|critical),
state, subject, metric, period, detected_at, updated_at,
comparability{state, factors, reasons},
competing_evidence[{evidence_id, source_id, value, currency, units,
                    published_at, adjusted, version}],
competing_claims[], resolution{state, explanation, evidence_ids,
rule, resolved_at, actor}, history[{from, to, at, explanation,
evidence_ids, rule, actor}]
```

Severity by relative spread: `>5%` high, `>1%` medium, else low.

## Lifecycle (append-only)

```
OPEN → UNDER_REVIEW → EXPLAINED | RESOLVED | UNRESOLVED | SUPERSEDED
```

- `EXPLAINED` / `RESOLVED` / `UNRESOLVED` **require a non-empty
  explanation** (`ConflictStateError` otherwise);
- `RESOLVED` additionally **requires resolution evidence ids**;
- every transition appends to `history`; competing evidence rows are
  never modified or deleted — resolution adds an explanation on top;
- illegal edges (e.g. `RESOLVED → OPEN`) raise `ConflictStateError`.

## Documented auto-rules (`DOCUMENTED_RULES`)

| Rule id | Effect |
|---------|--------|
| `revision-supersedes-v1` | revision-flagged disagreements auto-`EXPLAINED` (both values preserved, rule recorded) |
| `duplicate-collapsed-v1` | documented helper for duplicate pairs (used by tests/manual flows) |

Unknown rules are rejected — nothing resolves by wishful thinking.

## Claim-vs-claim conflicts

`detect_claims(a, b)` opens a `CLAIM_CONFLICT` only when subject,
predicate, period **and** currency align while values differ.
Different subjects/predicates/periods/currencies never conflict.
