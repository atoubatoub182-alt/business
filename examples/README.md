# Phase 2 Offline Examples

Runnable, fully offline examples for the Phase 2 platform. Each
script builds a real engine over a temporary SQLite database, uses
the in-repo `mock` AI provider where AI is involved, prints what
happened, asserts the invariants, and exits `0`. No network access
is required or attempted.

Run from the repository root:

```bash
python3 examples/01_market_quality.py
python3 examples/02_screening_shariah.py
python3 examples/03_research_report.py
python3 examples/04_agents_features_mission.py
```

| Example | What it demonstrates |
|---------|----------------------|
| `01_market_quality.py` | Instrument registration, OHLCV ingest, provider conflict kept-not-merged, quality scores with honest notes, explicit availability status, as-of queries (no look-ahead) |
| `02_screening_shariah.py` | Composable AND/OR/NOT screens with PASS/FAIL/**UNEVALUABLE** explanations, evidence-based Shariah (missing ≠ compliant), universe run counts |
| `03_research_report.py` | `full_research` orchestrator run (required/optional/unevaluable steps), the **14-section** report rendered as markdown, evidence claim + persistence round-trip |
| `04_agents_features_mission.py` | The 8 specialist agents through `ai.inference` (mock), budget emergency-stop blocking runs, the 8 advanced features (x-ray/trap/time-machine/…), mission-control status |

`_harness.py` is the shared offline engine builder (self-contained —
examples do not import `tests/`).

Every example asserts its invariants; a non-zero exit means an
invariant broke.
