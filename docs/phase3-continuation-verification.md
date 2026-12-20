# Phase 3 continuation verification — partial

## Git and recovery

See `phase3-continuation-matrix.md` for the verified working-tree archive,
remote comparison and integration commit. The archive is under `/tmp` and is
not durable storage. No remote branch was force-updated.

## Checks

- Integrated regression: `.venv/bin/python -m pytest tests/ -q -ra --tb=line`.
  The current run result is recorded in the delivery report. The pre-change
  integrated baseline passed with one skip: `test_background_adapters.py:246`
  because `ai.budget` is not registered in that configuration.
- Targeted strict replay and numerical adversarial checks:
  `.venv/bin/python -m pytest tests/test_experiments_partial.py tests/test_montecarlo_validation.py -q --tb=short`.
- Security regression: `tests/test_security.py tests/test_phase2_security.py
  tests/test_quant_strategy.py` passed; this is not a comprehensive Phase 3
  security audit.
- Four existing Phase 2 offline examples (`examples/01_*.py` to `04_*.py`)
  exited 0. Phase 3 examples are still missing.
- `python -m compileall -q omar_backtest omar_experiments omar_quant` passed.
- `pip wheel . --no-deps` built successfully. Before the package-discovery
  change the wheel omitted the Phase 2 packages and Phase 3 packages; afterward
  it included them. Imports of market, background, quant, backtest and
  experiments Monte Carlo were verified from the installed wheel outside the
  repository. This does not verify all package APIs or integrations.

## One benchmark smoke measurement — not a performance certification

CPython 3.11.2, Linux 6.1.158+ x86_64/glibc 2.36; processor model and memory
not reported. Fixture: 250 deterministic returns, block bootstrap, 500 samples,
seed 42, one 10-sample warm-up, five measured repetitions via
`time.perf_counter()`. Seconds: 0.0616, 0.0587, 0.0587, 0.0586, 0.0589;
mean 0.0593. Memory was not measured. No other subsystem has been benchmarked
here; no production throughput claim follows.

## Outstanding

Input manifests remain incomplete; strict reproduction is rejected. Historical
availability, within-window action look-ahead, price-scale consistency,
corporate-action accounting, paper accounts, background monitoring, quant AI,
full experiment recovery, cross-module flows, Phase 3 examples, broad security
review and most benchmarks remain unresolved. Numerical stress tests are only
one small part of Monte Carlo completion.
