# Ingestion Pipeline (18 steps)

`IngestionPipeline.ingest(payload)` in `ingestion.py`. Accepts a
single record (`{"kind": …, …}`), a batch
(`{"kind": "batch", "items": [...]}`) or a raw list.

## The 18 steps

1. **Validate schema** — unknown kinds rejected per record.
2. **Identify type** — entity / instrument / fact / relationship /
   event / analysis / observation / task_context.
3. **Resolve entities** — names through `EntityResolutionService`
   (never guessing ambiguity away).
4. **Identify existing** — content-hash / dedup-key lookups.
5. **Deduplicate** — identical content → `duplicates` counter, not
   a new row.
6. **Extract candidates** — structured fields only (no invented
   values).
7. **Link source/evidence** — refs validated against namespaces.
8. **Temporal check** — validity windows sanity-checked.
9. **Claim/conflict check** — contradicting facts are surfaced,
   not merged.
10. **Compare** — against existing knowledge for the subject.
11. **Detect revisions/supersession** — routed to the update
    engine.
12. **Apply admission policies** — `DEFAULT_ADMISSION_POLICIES`:
    entity/instrument/analysis/observation → `STORE_IMMEDIATELY`;
    fact/relationship → `REQUIRE_EVIDENCE`; event →
    `STORE_UNVERIFIED`; `REQUIRE_REVIEW` → `review_state=pending`.
13. **Persist accepted** — rows written, indexed.
14. **Preserve rejected/ambiguous** — reasons recorded in
    `memory_ingestion_items` (never silently dropped).
15. **Index** — `memory_search_docs` + `memory_fts`.
16. **Publish events** — `memory.ingestion_completed` /
    `memory.ingestion_failed`.
17. **Report** — `IngestionReport` (accepted/rejected/duplicates/
    ambiguous, per-item status+reason, batch_id).
18. **Audit persistence** — batch + item rows in
    `memory_ingestion_batches` / `memory_ingestion_items`.

## Guarantees (tested)

- **Partial success**: one bad record never corrupts the batch —
  per-record try/except, valid records still land.
- **Idempotency**: re-ingesting identical input yields
  `duplicates == N`, `accepted == 0`.
- **No unbounded duplicates**: repeated identical evidence cannot
  create unlimited facts (content-hash identity).
- Events: `memory.ingestion_completed` carries
  `schema: memory.v1` and the counters.
