# Retrieval

`RetrievalService` (`retrieval.py`) answers questions with
transparent, deterministic ranking. Every result carries its
method, match reason and score components — no opaque numbers.

## Methods

| Method | When used |
|--------|-----------|
| `structured` | exact-ID lookups, typed filters (subject, predicate, verification state, time window, object type) |
| `lexical_fts5` | free-text against `memory_fts` (porter-tokenized) |
| `lexical_fallback` | LIKE scan when FTS5 is unavailable (reported honestly) |
| `semantic` | **never** unless a real embedding provider is bound ([semantic-search.md](semantic-search.md)) |

`result.methods_used` always reflects what actually ran, e.g.
`["structured", "lexical_fts5"]`.

## Hybrid ranking (deterministic)

```
score = 0.45·lexical + 0.25·exact_id + 0.15·recency + 0.15·evidence
```

- `recency = 1/(1 + days/30)` bounded to [0.1, 1.0].
- `evidence_quality` from evidence-ref count (capped).
- Each item exposes `components` (all four values), `match_reason`
  and `relevance` — the ranking is auditable, not magic.

## Safety

- Query validation: empty → `RetrievalLimitError`; > 12 terms or
  > 200 chars rejected; input never interpolated raw into SQL
  (FTS queries are quoted token-by-token via `build_match_query`).
- Pagination: `limit`/`offset` with a hard `MAX_PAGE` cap.
- Time filter (`since`) and `verification_state` filter applied
  post-ranking, reported in the result metadata.
- `last_latency_ms` / `average_latency_ms` feed observability.

## Helpers

`related_to(entity)`, `instruments_of(entity)`,
`facts_for(entity)`, `events_for(entity, since, until)`.
