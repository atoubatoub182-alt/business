# Lexical Search (FTS5 + fallback)

## Primary: SQLite FTS5

`memory_fts` is a virtual table:

```sql
CREATE VIRTUAL TABLE memory_fts USING fts5(
  object_id UNINDEXED, object_type UNINDEXED, title, body,
  tokenize='porter unicode61')
```

- Synced transactionally with `memory_search_docs` by
  `index_document()` (fact/entity/event/analysis upserts and
  archival all re-index).
- Ranked by `bm25()` (lower = better).
- Phrase search: quoted terms in the user query are preserved as
  phrases; every term is quoted individually by
  `build_match_query()` so operators (`OR`, `AND`, `NEAR`,
  `*`, `"`) in user input can never change query semantics.

## Query safety (tested)

- `revenue" OR 1=1 --` → inert: parsed as quoted tokens, table
  intact afterwards.
- Empty query → `RetrievalLimitError("query empty")`.
- > 12 terms / > 200 chars → `RetrievalLimitError` (bounded work).

## Fallback: LIKE

If FTS5 creation fails (e.g. SQLite compiled without FTS5),
`ensure_schemas()` sets `_fts_supported=False` instead of raising;
`fts_search()` degrades to `like_search()`:

- SQL `LIKE '%needle%'` with proper `%`/`_` escaping, plus a
  Python-side case-insensitive check.
- `methods_used` reports **`lexical_fallback`** — callers and
  health checks can always tell which path ran.

The fallback is a genuine, tested code path (tests flip
`_fts_supported` off and assert results + method label), not a
stub.

## Honesty rule

Lexical results are never described as semantic matches; the
word "semantic" appears in output only when a real embedding
provider served the query.
