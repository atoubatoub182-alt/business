# Update Engine

`MemoryUpdateEngine` (`updates.py`) classifies every incoming piece
of knowledge and never overwrites history.

## The 8 decisions

| Decision | Meaning | Effect |
|----------|---------|--------|
| `ADD` | no prior knowledge for subject+predicate | new fact stored |
| `CONFIRM` | same value + overlapping evidence | evidence may attach; counted as duplicate by ingestion |
| `REVISE` | newer `recorded_at` + evidence, value differs | append-only revision (previous snapshotted) |
| `SUPERSEDE` | all prior observations superseded | new fact stored, old linked via `superseded_by` |
| `CONTRADICT` | conflicting value from evidence | incoming stored as a **separate** fact with `metadata.conflicts_with` and `verification_state=disputed`; the original is untouched |
| `NEW_RELATION` | new relationship knowledge | routed to relationship store |
| `END_VALIDITY` | knowledge ends | validity closed, history kept |
| `NEEDS_RESOLUTION` / `NEEDS_VERIFICATION` / `PENDING` | ambiguous / unverified / review-gated | parked, never promoted |

## Change-kind vocabulary

`new`, `corrected`, `historical_revision`, `source_correction`,
`interpretation`, `methodology` — recorded on every revision row so
a *why* always accompanies a *what*.

## Rules encoded

- Historical facts are never overwritten: every change appends a
  `KnowledgeRevision` snapshot of the previous state first.
- A revised indicator never erases the published value — the old
  version remains reconstructable (see
  [historical-reconstruction.md](historical-reconstruction.md)).
- Unverified and disputed knowledge is preserved as-is; the engine
  cannot promote it.
- `sync_verification` raises verification state **only** through
  `omar_evidence` claim ranks — it can never bypass evidence.
- Decimal comparison uses relative tolerance 1e-9 within the same
  units; differing units are never treated as equal.
