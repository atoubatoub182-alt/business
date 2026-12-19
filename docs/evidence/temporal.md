# Temporal Truth & Historical Reconstruction

## Five distinct times

| Concept | Field |
|---------|-------|
| when it happened | `payload.ts` / `reporting_period` |
| when it was published | `published_at` |
| when the system acquired it | `acquired_at` |
| when it was revised | revision chain (`evidence.revisions`, `REVISES` edges) |
| when a conclusion was valid | assessment `as_of` |

## As-of queries

```python
temporal.as_of(at, mode=PUBLISHED_BY)   # was it public then?
temporal.as_of(at, mode=POSSESSED_BY)   # did WE hold it then?
```

Both modes apply the cutoff **inside the query** (ISO-UTC string
comparison on indexed columns) — future rows are structurally
invisible, not post-filtered by hope.

```python
temporal.snapshot(subject, at, mode=…)   # reproducible set + digest
temporal.get_snapshot(snapshot_id)
temporal.changes_between(subject, t1, t2) # added / removed / surviving
```

Snapshots are idempotent: same subject+instant+mode → same
`snapshot_id` and `digest`.

## Revision chains

```python
temporal.revisions(evidence_id)       # append-only snapshots, oldest first
temporal.revision_chain(evidence_id)  # current version + parents + walk
```

Revised data never overwrites the original: `revise()` bumps the
version, the old payload stays in `evidence_revisions` (tests assert
the 0.4 → 0.5 chain keeps 0.4).

## Historical assessment (no look-ahead)

```python
temporal.historical_assess(claim, at)  # → verifier.verify(claim, as_of=at)
```

Because the verifier excludes `published_at > at` and
`acquired_at > at`, a historical run cannot be influenced by later
publications. Test evidence: evaluating yesterday sees only the
100-price support; evaluating today additionally sees the 70-price
publication and flips the claim to `DISPUTED`.

## Evaluation timestamps are reproducible

`as_of` is stored on every assessment; `assessment_id` hashes
`(claim_id, as_of, status, rules)` — re-running the same historical
question returns the same assessment id.
