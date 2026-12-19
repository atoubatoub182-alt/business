# Historical Reconstruction (temporal.py)

Two time axes, kept separate:

- **Valid time** — when the knowledge was true in the world
  (`valid_from`/`valid_to`).
- **System time** — when OMAR recorded it (`recorded_at`,
  `changed_at`).

## As-of queries

| Call | Returns |
|------|---------|
| `temporal.facts_as_of(subject, at=, mode=)` | facts known at `at` |
| `temporal.relationships_as_of(object, at=, mode=)` | relations known at `at` |
| `temporal.entity_as_of(entity, at)` (facade `reconstruct_as_of`) | entity + facts + relations view |
| `temporal.analyses_as_of(subject, at=)` | analyses evaluated ≤ at |
| `fact_as_of(fact_id, at)` (facade) | belief state of one fact at `at` |
| `temporal.revisions_of(type, id)` | append-only revision chain |

`mode` is `system_time` (default) or `valid_time`.

## No look-ahead (tested)

- `facts_as_of` drops any row whose `recorded_at > at` in **both**
  modes — future recordings never leak backwards.
- `fact_as_of` raises `TemporalMemoryError` when the fact's
  earliest recorded time (across the whole revision chain) is
  after `at`; `allow_future=True` opts into an explicitly labelled
  best-available reconstruction.
- `analyses_as_of` only returns analyses evaluated at or before
  `at`.

## Revision reconstruction

Each `KnowledgeRevision` snapshots the **previous** state;
`fact_as_of(t)` = snapshot of the first revision with
`changed_at > t` (state before the first later change), or the
current row when no later revision exists. With controlled
`recorded_at` on `revise_fact`, tests prove:

```
timeline: v1 "25.0" @-2900 → v2 "28.0" @-1000 → v3 "30.0" @-100
at -1500 → "25.0"    at -500 → "28.0"    at 0 → "30.0"
```

## Snapshots & change sets

- `create_snapshot(scope="entity"|"facts", subject, at)` →
  deterministic `snap-{hash[:32]}` id, idempotent within the same
  second, digest changes when the underlying knowledge differs.
- `temporal.changes_between(subject, t1, t2)` → added / removed /
  surviving ids + digest comparison (t1 > t2 rejected).
- Relationship endings: `invalidate(at=…)` writes `valid_to`;
  reconstruction shows the relation inside its window and excludes
  it afterwards, while `status=None` queries still return it
  (history preserved).

## Relationship to evidence

Temporal guarantees mirror `omar_evidence`'s: validity and
recording time are distinct columns, revisions are append-only,
and reconstruction never invents rows that were not recorded by
the requested instant.
