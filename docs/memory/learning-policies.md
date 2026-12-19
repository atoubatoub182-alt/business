# Learning Policies

`MemoryLearningService` (`learning.py`) decides what new knowledge
is admitted — and refuses to let repetition manufacture truth.

## Admission policies (`types.AdmissionPolicy`)

| Policy | Behaviour |
|--------|-----------|
| `STORE_IMMEDIATELY` | persisted as-is (unverified unless evidence says otherwise) |
| `STORE_UNVERIFIED` | persisted, `verification_state=unverified` |
| `REQUIRE_EVIDENCE` | rejected unless evidence refs present (**default for facts/relationships**) |
| `REQUIRE_VERIFICATION` | accepted only through the evidence verification path |
| `REQUIRE_REVIEW` | stored with `review_state=pending`; appears in `review_queue()`; never auto-promoted |
| `REJECT` | refused with reason |
| `TASK_CONTEXT_ONLY` | allowed only in task context, never durable knowledge |

Defaults per kind live in `ingestion.DEFAULT_ADMISSION_POLICIES`
(documented in [ingestion.md](ingestion.md)) and are visible in
`status_report()["admission_policies"]`. `set_admission_policy`
changes them per kind; kinds are independent.

## The gate (tested)

- Repeated claims without evidence keep getting rejected —
  repetition never bypasses `REQUIRE_EVIDENCE`.
- `assertion_count` is metadata only: counting the same claim 3×
  changes nothing about verification state (stats carry an explicit
  note: *"repetition never increases credibility"*).
- `_verify_via_evidence(fact)` promotes **only** via
  `omar_evidence`: the fact needs evidence refs, and the state
  comes from a verified claim / verifier assessment — never from
  the AI saying so. AI can suggest; AI cannot verify.
- Copies of the same evidence are one evidence row (content-hash
  ids) — repeated copies are not independent corroboration
  (enforced upstream by `omar_evidence`).

## Knowledge gaps

`detect_gaps(subject_id)` compares stored predicates against
common financial fields (revenue, net income, total assets, CEO,
sector) and emits `memory.knowledge_gap_detected` — gaps are
*surfaced*, never silently filled.

## Patterns

`record_pattern(type, frequency=…, confidence=…)` records a
recurring structure observed **in the knowledge base** (bounded
in-memory, ≤ 500, `lp-…` ids). Patterns are observations about
OMAR's own data — never facts about the world, never verification,
and identical patterns increment a counter instead of multiplying.
