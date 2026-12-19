# Context Assembly (for `omar_ai`)

`ContextAssemblyService.assemble(objective, entity_ids=…, kind=…,
budget_tokens=…)` builds a `ContextBundle`: structured, labelled,
budgeted memory for AI consumption.

## Context kinds

`research`, `company`, `instrument`, `market`, `historical`,
`event`, `risk`, `strategy`, `economic`, `shariah`, `general` —
coerced, stored on the bundle. Financial + AI services built on
this are **information infrastructure**: no religious rulings, no
real-money trade recommendations.

## Labels (honest, from stored state)

| Label | Source |
|-------|--------|
| `VERIFIED FACT` | `verification_state=verified` |
| `SUPPORTED CLAIM` | supported / strongly / partially supported |
| `DISPUTED INFORMATION` | disputed / contradicted |
| `UNVERIFIED INFORMATION` | unverified / insufficient / outdated |
| `HISTORICAL OBSERVATION` | expired validity, past events, **all analyses** |
| `AI-GENERATED HYPOTHESIS` | `derivation.method=ai_extraction` (unless later verified) |
| `DERIVED CALCULATION` | deterministic/system derivation |
| `UNKNOWN` | anything else |

**Inclusion never upgrades a label.** An unverified fact placed in
context stays `UNVERIFIED INFORMATION` (tested). Temporal validity
outranks verification: a fact no longer valid at the context
instant is labelled historical even if once verified.

## Processing pipeline

1. objective → entities (explicit ids + name matches)
2. facts (structured + lexical retrieval, time/verification filters)
3. evidence + claim refs attached to each item
4. events for entities
5. historical analyses (always labelled history)
6. missing-information detection (explicit `missing[]`, e.g.
   "no stored facts for …")
7. contradiction collection (`contradictions[]` from disputed facts)
8. ranking (relevance + evidence quality composite)
9. token budget: `estimated_tokens = chars/4`,
   default 2000, **20% dispute reserve** — disputed items are
   never budgeted out
10. dedupe by (object_type, object_id); references preserved
11. omissions counted per category and reported in `warnings`
    (never silent)
12. emit `memory.context_assembled` with exactly which object ids
    were used (`memories_used`)

## Guarantees (tested)

- Contradictions preserved under any budget.
- Unverified never presented as verified.
- Missing information reported, not omitted.
- Deterministic render: same knowledge → same projection.
