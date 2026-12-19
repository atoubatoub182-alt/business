# Testing

17 test groups in `tests/test_evidence_*.py` — **100% offline**:
local SQLite under `tmp_path`, deterministic fixtures, injected fake
`invoke` callables for AI paths. No network, no credentials, no
paid services, no live verification claims.

## Groups

| # | File | Focus |
|---|------|-------|
| 1 | test_evidence_foundation | timestamps/hashes/models/transitions/security helpers (34) |
| 2 | test_evidence_sources | profiles, 10-dimension reliability, dependencies, independence (11) |
| 3 | test_evidence_registry | record/revise/invalidate/idempotency/integrity (11) |
| 4 | test_evidence_claims | creation, transitions, history, dependencies, review (8) |
| 5 | test_evidence_verification | 18-step pipeline: all statuses, look-ahead, AI caps (13) |
| 6 | test_evidence_conflicts | comparability-first detection + lifecycle (10) |
| 7 | test_evidence_temporal | as-of modes, snapshots, revisions, no look-ahead (7) |
| 8 | test_evidence_graph | links, traversal, cycles, caps, integrity (9) |
| 9 | test_evidence_confidence | dimensions, degradation, policies (7) |
| 10 | test_evidence_domain | six validators + comparability matrix (13) |
| 11 | test_evidence_ai | extraction schema, provenance, injection, no self-verify (9) |
| 12 | test_evidence_reporting | 16 sections, JSON safety, honest summaries (5) |
| 13 | test_evidence_persistence | schemas, restart, idempotency, audit, append-only (8) |
| 14 | test_evidence_security | size caps, unsafe URLs, secrets, injection, traversal bounds (9) |
| 15 | test_evidence_performance | bulk ingest, repeated verify, bounded memory, concurrency (8) |
| 16 | test_evidence_events | all mission event topics + persistence-before-event ordering (6) |
| 17 | test_evidence_module_lifecycle | services, hooks, health, restart (7) |

## Running

```bash
python3 -m pytest tests/ -o addopts=""                        # full suite
python3 -m pytest tests/test_evidence_*.py -o addopts=""      # phase 1.5
python3 -m pytest tests/test_evidence_performance.py -o addopts="" -s  # EV_PERF lines
python3 docs/evidence/examples.py                             # ALL EXAMPLES OK
```

(pyproject `addopts = "-q"` suppresses the summary; override with
`-o addopts=""`.)

## Deterministic fixtures

- `tests/evidence_utils.py`: `make_evidence_engine(tmp_path, …)`,
  `market_evidence(...)`, `quote_claim(...)`, fixed `ts(minutes)`
  clock, five seeded source profiles (official/primary, wires,
  aggregator);
- AI tests bind `lambda prompt: …` fakes — including failure and
  prompt-injection cases;
- concurrency test uses `threading.Barrier(6)` × 20 records.

## Policy

- **No fake live tests** — nothing here pretends an external service
  responded;
- existing 1,623 prior tests must stay green (regression run after
  every batch);
- fixes strengthen implementation — tests are never weakened to pass.
