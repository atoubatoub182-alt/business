# Source Identity & Reliability

## SourceProfile

```
source_id, source_type (regulatory|exchange|central_bank|company|
news_provider|aggregator|research|user|system|unknown),
organization, official (True|False|None), primary (True|False|None),
owner, upstream_source_ids, categories, publication_behavior,
limitations, notes, metadata_version, created_at, updated_at
```

**Unknown is `None`, never `False`** — missing classification is
exposed, not dressed up. Re-registering identical content is a no-op;
changed content bumps `metadata_version`.

## The ten dimensions

`ReliabilityDimension`: authenticity, authority, directness,
traceability, historical_accuracy, timeliness, completeness,
methodological_transparency, independence, relevance.

Each dimension is evaluated **independently** with:

```python
reliability.observe(source_id, dim, value=0.9,
                    kind=MEASURED | ASSIGNED | UNASSESSED, note=…)
report = reliability.evaluate(source_id)
report.dimensions[dim] → {value, kind, observations,
                          measured_observations,
                          assigned_observations, note}
report.unassessed   # dimensions with no data (never imputed)
report.overall      # weighted mean of assessed dims, or None
report.methodology  # RELIABILITY_METHODOLOGY text
report.scoring_version  # "1.0"
```

Rules:

- measured observations outweigh assigned (weight 2× vs 1×),
  documented in the methodology string;
- the latest measured value wins over older ones; assigned never
  overrides measured;
- `overall` is withheld below `min_assessed_dimensions` (default 3)
  with an explicit note — **no false precision** (values rounded to
  2 decimals);
- `record_verification_outcome(source, agreed=…)` appends a *measured*
  historical-accuracy observation (running mean).

## Dependency mapping & independence (three-valued)

```python
dependencies.declare(source, upstream, confidence=1.0, basis="reprint")
dependencies.shared_upstream(a, b)   # → SHARED_UPSTREAM | UNKNOWN | SAME_SOURCE
dependencies.declare_independent(a, b, basis="…")   # rare, sourced
dependencies.assess_group([s1, s2, …])              # pairwise matrix
dependencies.independence_value(sources)            # (float|None, note)
```

- Five copies of one report → `shared_upstream_pairs ≥ 1`;
  `independence_value` counts only **positively established**
  independent pairs;
- no dependency data → `UNKNOWN` — *never* inferred independent;
- disjoint declared upstreams → still `UNKNOWN` (absence of overlap
  isn't proof);
- `upstream()` walks declared edges with cycle protection
  (diamond/cycle → no infinite loop, `cycle_free=True`).

The corroboration counter used by verification
(`ClaimVerifier._greedy_independent_count`) only adds a source when
it is `INDEPENDENT` from **every** source already counted — unknown
pairs never inflate the count.
