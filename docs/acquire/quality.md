# Data Quality Engine

`QualityEngine` assesses normalized records and compares sources.
Statuses:

```
VERIFIED | VALIDATED | PARTIALLY_VALIDATED | CONFLICTED | STALE
INCOMPLETE | INVALID | UNVERIFIED
```

## Assessment checks

`assess(record, *, category, required_fields, freshness_key,
previous_values, max_relative_change, duplicate_key)` runs:

1. **completeness** — required fields present? → INCOMPLETE
2. **validity** — values sane for the category? → INVALID
3. **freshness** — age vs the category's policy → STALE
4. **duplicates** — same `duplicate_key` seen before → issue recorded
5. **outlier** — jump vs `previous_values` beyond
   `max_relative_change` → flagged for review (value untouched)

Roll-up: worst status wins; `QualityReport.issues` keeps human-readable
details and `as_dict()` for events/storage.

## VERIFIED is never automatic

* Normal assessment never returns `VERIFIED` (test-enforced).
* `mark_verified(report)` is the **only** promotion path and applies
  solely to `VALIDATED`/`PARTIALLY_VALIDATED` — i.e. explicit human or
  second-source review.

## Cross-source comparison

```python
compare_sources([
    ("provider-a", Decimal("100.00"), {"retrieved_at": …}),
    ("provider-b", Decimal("105.00"), {"retrieved_at": …}),
], tolerance=0.001)
```

returns:

```json
{
  "status": "CONFLICTED",
  "conflict": true,
  "spread": 0.05,
  "independent_sources": 2,
  "shared_upstream": false,
  "values": [{"source": "provider-a", "value": "100.00", …},
             {"source": "provider-b", "value": "105.00", …}],
  "note": "disagreement preserved with provenance"
}
```

### Shared upstream ≠ correctness

```python
engine.set_source_origin("reprint-a", "wire-x")
engine.set_source_origin("reprint-b", "wire-x")
engine.set_source_origin("independent", "wire-y")
```

Two reprints of the same wire plus one independent dissent:
`independent_sources == 2`, `shared_upstream == true`, note
**"sources share an upstream; agreement is NOT verification"** — and
the conflict still stands. Every competing value is preserved; none is
overwritten by majority.

## Pipeline integration

After normalization the engine assesses each record, stores the status
on it (`rec["quality"]`), counts it in the monitor, emits
`data.quality_warning` for STALE/PARTIALLY_VALIDATED/INCOMPLETE, and
feeds same-slot observations from the store into `compare_sources`,
emitting `data.conflict_detected` (with all values) when they disagree.
