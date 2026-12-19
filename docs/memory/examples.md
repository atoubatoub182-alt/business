# Examples

Twelve runnable, offline demos in [`examples.py`](examples.py):

```bash
python3 docs/memory/examples.py
```

| # | Example | Demonstrates |
|---|---------|--------------|
| 1 | `example_company_entity` | canonical company entity with aliases + verified ticker |
| 2 | `example_instrument_link` | `resolve_or_create_instrument` → `asset:NASDAQ:AAPL` verified id, `LISTED_ON` edge |
| 3 | `example_evidence_backed_fact` | fact with evidence ref + claim → `VERIFIED FACT` label path |
| 4 | `example_relationship` | evidence-required significant relationship, validity window |
| 5 | `example_event_ingest` | event record + dedup on re-ingest + entity links |
| 6 | `example_fact_revision` | revise keeps old value reconstructable (append-only) |
| 7 | `example_ambiguous_entity` | same-name entities → `AMBIGUOUS` reviewable result, no auto-merge |
| 8 | `example_company_retrieval` | structured + lexical retrieval with transparent ranking |
| 9 | `example_research_context` | context bundle with labels, budgets, `memories_used` |
| 10 | `example_historical_reconstruction` | as-of queries + snapshots, no look-ahead |
| 11 | `example_disputed_fact_preserved` | contradiction survives update + cleanup |
| 12 | `example_semantic_unavailable` | honest semantic status + lexical fallback labelling |

Everything uses local SQLite under a temp dir: no network, no
credentials, no AI service, deterministic fixtures.
