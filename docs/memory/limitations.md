# Known Limitations & Non-Claims

Honest inventory of what is **not** claimed for `omar_memory`.

## Not implemented (by design / scope)

| Item | Reason |
|------|--------|
| Real embedding provider / live semantic search | Requires a real model + network; package ships the provider contract and honest `unavailable` state only. No paid deps, no fabricated vectors. |
| Automatic entity merging | Deliberately forbidden: merges need shared verified identifiers; name/ticker similarity never merges. |
| AI self-verification | AI may suggest entities/facts/relations/summaries; verification state changes only through `omar_evidence`. |
| External DB / vector DB / Redis / PG | Forbidden by scope — SQLite via `omar_data` only. |
| Religious rulings / trade recommendations | Financial+AI services are information infrastructure only. |

## Bounded / approximate behaviours

- **Semantic status**: `operational` and `live_verified` remain
  `False` offline even with a test double bound — interface tests
  are not live verification.
- **LIKE fallback** is substring matching, not linguistic matching;
  quality drops when FTS5 is absent (the method label says so).
- **Context token estimates** use 4 chars/token — an estimate,
  not a real tokenizer.
- **Learning patterns & assertion counts** are in-memory
  (bounded); they reset on restart — they are diagnostics, not
  durable knowledge.
- **`fact_as_of` reconstruction** returns the state *before* the
  first later revision; revisions recorded with wall-clock time
  are only separable when `recorded_at` was controllable (tests
  use a fixed clock).
- **Duplicate consolidation** only merges rows that exist —
  upstream content-hash idempotency prevents most duplicates from
  ever being written.
- **FTS5 availability** depends on the SQLite build; degradation
  is explicit, not silent.

## Performance claims

No wall-clock numbers are asserted beyond generous CI ceilings
(see [performance.md](performance.md)); no benchmark figure in
this documentation is invented.

## Security posture

Redaction, isolation and bounds are enforced and tested, but this
is application-layer hygiene inside a single process — it is not a
multi-tenant sandbox. Cross-workspace guards cover task context;
durable knowledge is a shared layer by design.
