# Limitations & Honest Scope

## Verdict summary

| Dimension | State |
|-----------|-------|
| Evidence/claim models, verification, conflicts, temporal, graph, confidence, security, persistence | **implemented + tested offline** (174 tests, 17 groups) |
| Integration with CoreEngine / omar_data / omar_acquire | **implemented + tested** |
| Live AI extraction | **not tested live** — AI optional; fake-invoke tests only; no model output is claimed real |
| External data / live sources | **not contacted** — evidence enters via tests, fixtures and module callers |
| Network verification of anything | **not performed** in this phase |

## Unimplemented requirements & reasons

| Item | Reason |
|------|--------|
| Live LLM extraction tests | no permitted AI credentials in sandbox; writing green "live AI" tests would be fake — fake-invoke coverage only |
| Automatic conflict resolution beyond documented rules | forbidden to auto-resolve genuine conflicts without documented rules; only `revision-supersedes-v1` and `duplicate-collapsed-v1` exist, both explained and test-covered |
| Cross-namespace evidence queries | namespace isolation is a Phase 1.3 guarantee; evidence lives in one namespace by design |
| Streaming/batch verification API | `verify()` is per-claim; batch orchestration belongs to Phase 1.4's job runner (out of scope here) |
| Provider-specific reliability statistics | no live verification history exists — `historical_accuracy` stays `UNASSESSED` until real outcomes are recorded |
| FTS/semantic evidence search | keyword/subject/instrument filters only; no embedding search (never invent embeddings) |
| Postgres/Redis backends | Phase 1.3 interfaces remain open; this phase uses SQLite/filesystem only (no external services) |
| Claim-level soft delete | claims/assessments are append-only by design; supersession is expressed via status transitions, not deletion |

## Known scope boundaries

- `NOT_APPLICABLE` requires candidates to examine: a completely
  empty store yields `INSUFFICIENT_EVIDENCE` (nothing to be
  inapplicable *to*);
- freshness thresholds (30d default) are engineering policy, not
  source SLAs;
- conflict detection currently pairs evidence through the verifier
  path and `detect_for_evidence`; pairwise scans across arbitrary
  historical pairs are caller-driven (bounded `limit`);
- `changes_between` reports id-set differences plus current digests;
  per-snapshot per-id digests are stored only for the snapshot set,
  not per row.

## Reproducing the evidence

```bash
python3 -m pytest tests/ -o addopts=""          # 1801 green (1627+174)
python3 -m pytest tests/test_evidence_*.py -o addopts="" -s   # EV_PERF lines
python3 docs/evidence/examples.py               # ALL EXAMPLES OK
```
