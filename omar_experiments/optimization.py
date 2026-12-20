"""Bounded parameter research — grid / random search with hard
limits, sensitivity and stability analysis.

Guarantees:

* Hard bound on experiment count (``max_experiments`` ≤ 200).
* Wall-clock budget checked between runs (``budget_seconds``).
* Deterministic randomized search (seeded ``random.Random``).
* Data-snooping exposure reported for every search.
* Best-in-sample results are NEVER presented as expected future
  performance — instability/overfitting warnings are attached.
"""

from __future__ import annotations

import itertools
import math
import random
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Sequence

from omar_quant.errors import BoundsError, QuantError

MAX_EXPERIMENTS = 200
MAX_PARAM_POINTS = 40


class OptimizationError(QuantError):
    pass


@dataclass
class OptimizationResult:
    kind: str
    group_id: str
    experiment_ids: list[str] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    best: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    snooping: dict[str, Any] = field(default_factory=dict)
    bounded: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "group_id": self.group_id,
            "experiment_ids": list(self.experiment_ids),
            "rows": self.rows, "best": self.best,
            "warnings": list(self.warnings),
            "snooping": self.snooping,
            "bounded": self.bounded,
            "disclaimer": (
                "best historical parameters are NOT expected "
                "future performance — selection bias applies"),
        }


class OptimizationService:
    def __init__(self, experiments: Any) -> None:
        self._experiments = experiments
        self._cancelled: set[str] = set()

    def cancel(self, group_id: str) -> None:
        self._cancelled.add(group_id)

    # ------------------------------------------------------ grid
    def grid_search(self, *, template: str, universe: Sequence[str],
                    param_grid: Mapping[str, Sequence[Any]],
                    start: str, end: str,
                    strategy_id: str = "",
                    sim_config: Mapping[str, Any] | None = None,
                    cost_model: Mapping[str, Any] | None = None,
                    group_id: str = "",
                    metric: str = "sharpe",
                    max_experiments: int = MAX_EXPERIMENTS,
                    budget_seconds: float = 60.0
                    ) -> OptimizationResult:
        if not param_grid:
            raise OptimizationError("param_grid required")
        if max_experiments < 1 or max_experiments > MAX_EXPERIMENTS:
            raise BoundsError(
                f"max_experiments must be in [1, {MAX_EXPERIMENTS}]")
        axes = []
        for name, values in param_grid.items():
            vals = list(values)
            if not vals:
                raise OptimizationError(
                    f"param {name!r} has no values")
            if len(vals) > MAX_PARAM_POINTS:
                raise BoundsError(
                    f"param {name!r} exceeds {MAX_PARAM_POINTS} "
                    "points")
            axes.append((name, vals))
        count = math.prod(len(v) for _, v in axes)
        if count > max_experiments:
            raise BoundsError(
                f"grid has {count} combinations > bound "
                f"{max_experiments} — narrow the grid or raise the "
                "explicit bound",
                context={"combinations": count})
        combos = list(itertools.product(*[v for _, v in axes]))
        return self._execute(
            kind="grid", template=template, universe=universe,
            combos=[dict(zip([n for n, _ in axes], c))
                    for c in combos],
            start=start, end=end,
            strategy_id=strategy_id or f"opt.{template}",
            sim_config=sim_config, cost_model=cost_model,
            group_id=group_id, metric=metric,
            budget_seconds=budget_seconds)

    # ---------------------------------------------------- random
    def random_search(self, *, template: str,
                      universe: Sequence[str],
                      param_space: Mapping[str, Sequence[Any]],
                      n_experiments: int, seed: int = 42,
                      start: str, end: str,
                      strategy_id: str = "",
                      sim_config: Mapping[str, Any] | None = None,
                      cost_model: Mapping[str, Any] | None = None,
                      group_id: str = "",
                      metric: str = "sharpe",
                      budget_seconds: float = 60.0
                      ) -> OptimizationResult:
        if n_experiments < 1 or n_experiments > MAX_EXPERIMENTS:
            raise BoundsError(
                f"n_experiments must be in [1, {MAX_EXPERIMENTS}]")
        if not param_space:
            raise OptimizationError("param_space required")
        rng = random.Random(seed)
        axes = [(k, list(v)) for k, v in param_space.items()]
        for name, vals in axes:
            if not vals:
                raise OptimizationError(
                    f"param {name!r} has no values")
        combos: list[dict[str, Any]] = []
        seen: set[tuple] = set()
        attempts = 0
        while len(combos) < n_experiments and \
                attempts < n_experiments * 50:
            attempts += 1
            c = {name: rng.choice(vals) for name, vals in axes}
            key = tuple(sorted((k, str(v))
                               for k, v in c.items()))
            if key in seen:
                continue
            seen.add(key)
            combos.append(c)
        return self._execute(
            kind="random", template=template, universe=universe,
            combos=combos, start=start, end=end,
            strategy_id=strategy_id or f"opt.{template}",
            sim_config=sim_config, cost_model=cost_model,
            group_id=group_id or f"random-seed{seed}",
            metric=metric, budget_seconds=budget_seconds,
            extra_warnings=[
                f"randomized search seed={seed} (deterministic)"])

    # ------------------------------------------------- sensitivity
    def sensitivity(self, *, template: str,
                    universe: Sequence[str],
                    base_params: Mapping[str, Any],
                    param: str, deltas: Sequence[Any],
                    start: str, end: str,
                    metric: str = "sharpe",
                    sim_config: Mapping[str, Any] | None = None
                    ) -> dict[str, Any]:
        """Re-run with one parameter perturbed (bounded ≤11 pts)."""
        if len(deltas) > 11:
            raise BoundsError("sensitivity capped at 11 deltas")
        rows: list[dict[str, Any]] = []
        base_value = base_params.get(param)
        group = f"sens.{param}"
        for i, d in enumerate(deltas):
            params = dict(base_params)
            params[param] = d
            exp = self._experiments.create(
                name=f"sensitivity {param}={d}",
                strategy_id=f"opt.{template}", strategy_version="1",
                template=template, params=params,
                universe=universe, start=start, end=end,
                sim_config=sim_config or {}, group_id=group,
                random_seed=i)
            exp = self._experiments.run(exp.experiment_id)
            m = exp.result.get("metrics", {})
            evaluable = exp.result.get("status") == "ok"
            rows.append({
                "param_value": d,
                "base_value": base_value,
                "metric": m.get(metric, {}).get("value") if evaluable else None,
                "experiment_id": exp.experiment_id,
                "unevaluable": (m.get(metric, {}).get("unevaluable_reason", "")
                                if evaluable else "backtest result is unevaluable"),
            })
        values = [r["metric"] for r in rows
                  if isinstance(r["metric"], (int, float))]
        spread = None
        if len(values) >= 2 and max(values) != min(values):
            spread = (max(values) - min(values)) / \
                abs(max(values) or 1e-12)
        warnings = []
        if spread is not None and spread > 0.5:
            warnings.append(
                f"metric {metric!r} varies {spread:.0%} across "
                f"{param!r} perturbations — high sensitivity / "
                "parameter instability")
        return {"param": param, "rows": rows,
                "relative_spread": spread,
                "warnings": warnings,
                "metric": metric,
                "note": "sensitivity is in-sample — stability is "
                        "necessary, not sufficient, for robustness"}

    # -------------------------------------------------- internals
    def _execute(self, *, kind: str, template: str,
                 universe: Sequence[str],
                 combos: Sequence[Mapping[str, Any]],
                 start: str, end: str, strategy_id: str,
                 sim_config: Mapping[str, Any] | None,
                 cost_model: Mapping[str, Any] | None,
                 group_id: str, metric: str,
                 budget_seconds: float,
                 extra_warnings: Sequence[str] = ()
                 ) -> OptimizationResult:
        group_id = group_id or f"{kind}.{template}"
        result = OptimizationResult(kind=kind, group_id=group_id)
        result.warnings.extend(extra_warnings)
        t0 = time.monotonic()
        for i, params in enumerate(combos):
            if group_id in self._cancelled:
                result.warnings.append(
                    f"cancelled after {i}/{len(combos)} runs")
                break
            if time.monotonic() - t0 > budget_seconds:
                result.warnings.append(
                    f"wall-clock budget {budget_seconds}s exceeded "
                    f"after {i}/{len(combos)} runs — remaining "
                    "combinations skipped (bounded)")
                break
            exp = self._experiments.create(
                name=f"{kind} {template} #{i}",
                strategy_id=strategy_id, strategy_version="1",
                template=template, params=dict(params),
                universe=universe, start=start, end=end,
                sim_config=dict(sim_config or {}),
                cost_model=dict(cost_model or {}),
                group_id=group_id, random_seed=i)
            try:
                exp = self._experiments.run(exp.experiment_id)
            except Exception as exc:
                result.rows.append({
                    "params": dict(params),
                    "experiment_id": exp.experiment_id,
                    "error": f"{type(exc).__name__}: {exc}"})
                continue
            m = exp.result.get("metrics", {})
            evaluable = exp.result.get("status") == "ok"
            result.experiment_ids.append(exp.experiment_id)
            result.rows.append({
                "params": dict(params),
                "experiment_id": exp.experiment_id,
                "metric": m.get(metric, {}).get("value") if evaluable else None,
                "unevaluable": (m.get(metric, {}).get("unevaluable_reason", "")
                                if evaluable else "backtest result is unevaluable"),
                "total_return": m.get("total_return", {}).get(
                    "value"),
                "max_drawdown": m.get("max_drawdown", {}).get(
                    "value"),
                "trades": exp.result.get("trade_count"),
            })
        scored = [r for r in result.rows
                  if isinstance(r.get("metric"), (int, float))]
        if scored:
            result.best = max(scored, key=lambda r: r["metric"])
            result.warnings.append(
                "best-in-sample selection — treat as hypothesis, "
                "not expected performance; validate out-of-sample "
                "(see walk-forward)")
        else:
            result.warnings.append(
                "no evaluable results — metric UNEVALUABLE for "
                "every combination")
        if len(result.rows) > 30:
            result.warnings.append(
                f"{len(result.rows)} combinations searched — "
                "data-snooping risk elevated")
        result.snooping = self._experiments.snooping_report(
            strategy_id)
        result.bounded = {
            "max_experiments": MAX_EXPERIMENTS,
            "combos_offered": len(combos),
            "runs_completed": len(result.experiment_ids),
            "budget_seconds": budget_seconds,
            "elapsed_seconds": round(time.monotonic() - t0, 3),
            "cancelled": group_id in self._cancelled,
        }
        return result
