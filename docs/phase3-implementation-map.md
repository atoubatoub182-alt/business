# Phase 3 Implementation Map — Quantitative Intelligence & Simulation

Branch `arena/fa094b92-business`, base `6b49362` (+ test-anchor
repair `1be4eef`). Baseline verified: **2493 tests, exit 0**.

## Scope guard (hard)

Research / historical testing / paper simulation ONLY. No real-money
execution, no live orders, no wallets, no transfers. Every order,
position, balance and execution lives in an isolated simulation
environment identified by an explicit `simulation_mode` marker.
No brokerage connector exists anywhere in the codebase; security
tests assert this.

## Package consolidation (4 packages, no cycles)

| Package | Module id | Groups | Responsibility |
|---|---|---|---|
| `omar_quant` | `quant.foundation` | A+B | quant models, dataset snapshots, restricted expression language, declarative strategy specs + validation + lifecycle + templates, feature engine (delegates indicators to `analysis.technical`) |
| `omar_backtest` | `backtest.engine` | C+D+E+F | chronological bar-event simulation, simulated execution (orders/fills/slippage/fees), portfolio accounting, risk metrics, position sizing, audit trail |
| `omar_experiments` | `experiments.research` | G+H+I+K | experiment persistence + reproducibility, bounded optimization, walk-forward/OOS, Monte Carlo, regimes, correlation/exposure, robustness detector, comparison, strategy laboratory, research bridge, structured reports |
| `omar_paper` | `paper.trading` | J | persistent paper accounts, order lifecycle, strategy attachment, background monitoring, recovery, reset-with-audit |

Dependency DAG: `quant → (data, market, analysis, finance?)`;
`backtest → quant + market + data`; `experiments → backtest + quant
(+ ai? no — AI only via omar_intelligence)`; `paper → backtest +
quant + background`. `omar_intelligence` gains 6 quant agent specs
(QUANT_AGENTS, AGENTS stays 8 for the Phase 2 contract).

## Integration seams

- **Snapshots** record provider ids, intervals, ranges, quality,
  gaps, currencies, open conflicts, content hash → experiments
  reference snapshots (reproducibility).
- **Background**: `paper.monitor` evaluates strategies via a
  registered `paper.evaluate` handler (payload, context) — no new
  scheduler.
- **Memory/Evidence**: experiments record `experiment.published`
  facts + provenance claims when those services exist (optional
  DependencySpecs, recorded `link_errors`, never swallowed silently).
- **Intelligence**: QUANT_AGENTS analyze structured results only
  (cite experiment ids/snapshots), through `ai.inference` (budget
  enforced by existing service).

## Groups & order

A (quant foundation) → B (strategy engine = part of A package) →
C+D+E (backtest engine + execution + portfolio) → F (risk+sizing) →
G (experiments) → H (walk-forward/optimization/robustness) →
I (Monte Carlo/regimes/correlation/comparison/reports/lab/bridge) →
J (paper trading) → K (AI + cross-module integration) → L (final
verification: regression, security, docs, examples, perf, report).

## Key decisions

1. Expression language: hand-written tokenizer + recursive-descent
   parser, Decimal arithmetic, whitelisted indicator functions,
   complexity bounds (≤200 tokens, depth ≤16, nodes ≤256) — **no
   eval/exec/imports/attribute access anywhere** (security-tested).
2. Signals derive from expressions over feature rows; features are
   computed causally (left-to-right) from `analysis.technical` with
   warm-ups `None` — no look-ahead by construction + mutation tests.
3. Fill model default: next-bar open (never same-bar close), with
   spread/slippage/fees in bps; partial fills when volume-limited.
4. Risk metrics return UNEVALUABLE on insufficient samples
   (documented minimums); formulas documented in docstrings +
   `docs/phase3-risk-formulas.md`.
5. Optimization hard-bounded (max experiments, wall-clock budget,
   cancellation); deterministic seeds for random search + Monte
   Carlo; instability/overfitting warnings always reported.
6. Snapshot content hash = sha256 over ordered
   `(instrument, ts, ohlcv)` rows — reproducible input selection.
