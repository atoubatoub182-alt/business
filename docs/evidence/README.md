# Evidence & Truth Infrastructure — Phase 1.5

`omar_evidence` turns raw acquired information into **traceable,
verifiable, time-aware, evidence-backed claims** — without ever
converting uncertainty into certainty.

| # | Guide | Contents |
|---|-------|----------|
| 1 | [Architecture](architecture.md) | Module wiring, services, event flow |
| 2 | [Evidence model](evidence-model.md) | `EvidenceRecord`, types, hashes, integrity |
| 3 | [Claims](claims.md) | `ClaimRecord`, 11 statuses, transitions |
| 4 | [Source reliability](source-reliability.md) | 10 dimensions, shared upstreams, independence |
| 5 | [Verification](verification.md) | 18-step pipeline, status rules |
| 6 | [Contradictions](contradictions.md) | Comparability first, conflict lifecycle |
| 7 | [Temporal truth](temporal.md) | As-of queries, snapshots, no look-ahead |
| 8 | [Evidence graph](graph.md) | Relationships, bounded traversal |
| 9 | [Confidence](confidence.md) | Explainable dimensions, versioned policy |
| 10 | [Financial domain](financial-domain.md) | Six extensible validators |
| 11 | [AI boundaries](ai-boundaries.md) | What AI may/may not do |
| 12 | [Security](security.md) | Untrusted content, secrets, bounds |
| 13 | [Persistence](persistence.md) | 12 schemas over `omar_data` |
| 14 | [Public API](api.md) | Services and method surface |
| 15 | [Integration](integration.md) | CoreEngine registration + config |
| 16 | [Testing](testing.md) | The 17 test groups, offline rules |
| 17 | [Limitations](limitations.md) | Honest scope boundaries |

Runnable examples: [`examples.py`](examples.py)
(`python docs/evidence/examples.py` → `ALL EXAMPLES OK`).

## Honest status

| Dimension | State |
|-----------|-------|
| Architecture + deterministic verification | **implemented and tested** (174 tests, 17 groups) |
| Persistence via `omar_data` repositories | **implemented** (12 schemas, restart-tested) |
| Live AI extraction | **not required and not tested live** — AI is optional; deterministic paths verified offline with a fake `invoke` |
| External data sources | none contacted — evidence enters from tests/fixtures/other modules; no network dependency |

**No feature is claimed because its interface exists.** Every status
above reflects executed tests.

## Quickstart

```python
from omar_core import CoreEngine
from omar_data import DataInfrastructureModule
from omar_evidence import EvidenceTruthModule, EvidenceType, ClaimCategory

engine = CoreEngine({"modules": {
    "data.infrastructure": {},
    "evidence.truth": {},
}})
engine.register_module(DataInfrastructureModule())
engine.register_module(EvidenceTruthModule())
engine.start()

ev = engine.get_service("evidence.registry")
rec, written = ev.record(
    evidence_type=EvidenceType.REGULATORY_FILING,
    source_id="sec_edgar",
    payload={"filing_id": "x-1", "value": "98000000000"},
    acquired_at="2026-12-18T10:00:00+00:00",
    subject="equity:NASDAQ:AAPL", metric="net_income",
    value="98000000000", period="FY2025")

verifier = engine.get_service("claims.verifier")
claim, _ = engine.get_service("claims.registry").create(
    text="AAPL net income was 98000000000 in FY2025",
    category=ClaimCategory.FUNDAMENTAL,
    subject="equity:NASDAQ:AAPL",
    predicate="net_income", value="98000000000", currency="USD",
    period_start="2025-01-01T00:00:00+00:00",
    period_end="2025-12-31T00:00:00+00:00")
assessment = verifier.verify(claim, as_of="2026-12-18T12:00:00+00:00")
print(assessment.status)          # verified (authoritative source)
engine.stop()
```

## Design principles

- **Evidence ≠ truth** — authentic source records support claims;
  they never make a claim true by themselves.
- **Copies ≠ corroboration** — shared upstream origins collapse
  apparent independence; unknown dependencies stay `UNKNOWN`.
- **No look-ahead** — historical assessments only see what was
  published/acquired by the evaluation instant.
- **AI never self-verifies** — model-origin evidence is capped below
  `VERIFIED` by deterministic rule.
- **Contradictions are preserved** — resolution appends explanations;
  competing values are never deleted.
- **Missing ≠ zero** — absent financial values stay `None`/null.
- **Everything explainable** — statuses come from named rules;
  confidence exposes dimensions, exclusions and uncertainty.
