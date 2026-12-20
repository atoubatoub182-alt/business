"""Walk-forward & out-of-sample evaluation — temporal discipline.

Invariants (enforced by :meth:`validate_plan`):

* every training window strictly precedes its test window
  (``train_end < test_start``)
* windows are chronological and non-overlapping in the test phase
* final out-of-sample results are reported SEPARATELY and are never
  fed back into parameter selection

Optimization happens on train only; the chosen parameters are
evaluated once on the matching test window. Cross-window parameter
stability is reported (unstable parameters ⇒ overfitting warning).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from omar_quant.errors import BoundsError, QuantError


class WalkForwardError(QuantError):
    pass


@dataclass(frozen=True)
class Window:
    index: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index,
                "train_start": self.train_start,
                "train_end": self.train_end,
                "test_start": self.test_start,
                "test_end": self.test_end}


@dataclass
class WalkForwardResult:
    plan: list[Window]
    mode: str
    windows: list[dict[str, Any]] = field(default_factory=list)
    oos_metrics: dict[str, Any] = field(default_factory=dict)
    chosen_params: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "plan": [w.to_dict() for w in self.plan],
            "windows": self.windows,
            "oos_metrics": self.oos_metrics,
            "chosen_params": self.chosen_params,
            "warnings": list(self.warnings),
            "disclaimer": "out-of-sample historical results — not "
                          "a forecast; selection still occurred "
                          "inside each train window",
        }


def _dt(s: str) -> datetime:
    v = datetime.fromisoformat(s)
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return v


def _iso(d: datetime) -> str:
    return d.isoformat(timespec="seconds")


def build_plan(start: str, end: str, *, train_days: int,
               test_days: int, mode: str = "rolling",
               step_days: int | None = None) -> list[Window]:
    """Rolling or expanding windows over [start, end)."""
    if train_days < 5 or test_days < 1:
        raise WalkForwardError(
            "train_days ≥ 5 and test_days ≥ 1 required")
    if mode not in ("rolling", "expanding"):
        raise WalkForwardError(f"unknown mode {mode!r}")
    if step_days is None:
        step_days = test_days
    if step_days < 1:
        raise WalkForwardError("step_days must be ≥ 1")
    s, e = _dt(start), _dt(end)
    if s >= e:
        raise WalkForwardError("start must precede end")
    windows: list[Window] = []
    idx = 0
    train_start = s
    while True:
        train_end = train_start + timedelta(days=train_days)
        test_start = train_end
        test_end = test_start + timedelta(days=test_days)
        if test_end > e:
            break
        windows.append(Window(
            index=idx, train_start=_iso(train_start),
            train_end=_iso(train_end - timedelta(seconds=1)),
            test_start=_iso(test_start),
            test_end=_iso(test_end - timedelta(seconds=1))))
        idx += 1
        if mode == "rolling":
            train_start = train_start + timedelta(days=step_days)
        # expanding: train_start fixed, train_end grows
        if mode == "expanding":
            train_start = s
            train_days += step_days
        if idx >= 100:
            raise BoundsError("walk-forward plan exceeds 100 windows")
    if not windows:
        raise WalkForwardError(
            "no windows fit the range — extend end or shrink "
            "train/test days")
    validate_plan(windows)
    return windows


def validate_plan(windows: Sequence[Window]) -> None:
    """Temporal-integrity gate (raises on leakage)."""
    if not windows:
        raise WalkForwardError("empty plan")
    prev_test_end = None
    for w in windows:
        if _dt(w.train_start) >= _dt(w.train_end):
            raise WalkForwardError(
                f"window {w.index}: train_start ≥ train_end")
        if _dt(w.train_end) >= _dt(w.test_start):
            raise WalkForwardError(
                f"window {w.index}: TRAIN LEAKS INTO TEST "
                f"(train_end {w.train_end} >= test_start "
                f"{w.test_start})")
        if _dt(w.train_end) == _dt(w.test_start) and \
                _dt(w.train_start) >= _dt(w.test_start):
            raise WalkForwardError(
                f"window {w.index}: train overlaps test")
        if _dt(w.test_start) >= _dt(w.test_end):
            raise WalkForwardError(
                f"window {w.index}: test_start ≥ test_end")
        if prev_test_end is not None and \
                _dt(w.test_start) < _dt(prev_test_end):
            raise WalkForwardError(
                f"window {w.index}: test windows out of order")
        prev_test_end = w.test_end


class WalkForwardService:
    """Optimize on train, evaluate once on test, per window."""

    def __init__(self, optimization: Any, experiments: Any) -> None:
        self._opt = optimization
        self._experiments = experiments

    def run(self, *, template: str, universe: Sequence[str],
            param_grid: Mapping[str, Sequence[Any]],
            start: str, end: str, train_days: int,
            test_days: int, mode: str = "rolling",
            step_days: int | None = None,
            metric: str = "sharpe",
            sim_config: Mapping[str, Any] | None = None,
            max_experiments_per_window: int = 30
            ) -> WalkForwardResult:
        plan = build_plan(start, end, train_days=train_days,
                          test_days=test_days, mode=mode,
                          step_days=step_days)
        result = WalkForwardResult(plan=list(plan), mode=mode)
        oos_curves: list[tuple[str, float]] = []
        compounded = 1.0
        for w in plan:
            # 1) optimize strictly inside the train window
            opt = self._opt.grid_search(
                template=template, universe=universe,
                param_grid=param_grid,
                start=w.train_start, end=w.train_end,
                strategy_id=f"wf.{template}",
                sim_config=sim_config,
                group_id=f"wf{w.index}.train",
                metric=metric,
                max_experiments=max_experiments_per_window)
            if opt.best is None:
                result.warnings.append(
                    f"window {w.index}: no evaluable train result "
                    "— test skipped (honest gap)")
                result.windows.append({
                    "window": w.to_dict(),
                    "train_best": None, "test": None,
                    "status": "train_unevaluable"})
                continue
            params = dict(opt.best["params"])
            result.chosen_params.append(params)
            # 2) evaluate chosen params ONCE on the test window
            exp = self._experiments.create(
                name=f"wf{w.index} oos",
                strategy_id=f"wf.{template}", strategy_version="1",
                template=template, params=params,
                universe=universe, start=w.test_start,
                end=w.test_end, sim_config=dict(sim_config or {}),
                group_id=f"wf{w.index}.test")
            exp = self._experiments.run(exp.experiment_id)
            m = exp.result.get("metrics", {})
            test_row = {
                "experiment_id": exp.experiment_id,
                "total_return": m.get("total_return", {}).get(
                    "value"),
                "sharpe": m.get("sharpe", {}).get("value"),
                "max_drawdown": m.get("max_drawdown", {}).get(
                    "value"),
                "trades": exp.result.get("trade_count"),
            }
            # concatenate OOS equity (log-additive via returns)
            curve = exp.result.get("equity_curve", [])
            if curve and float(curve[0][1]) > 0:
                first = float(curve[0][1])
                for ts, eq in curve:
                    oos_curves.append((ts, compounded * float(eq) / first))
                compounded = oos_curves[-1][1]
            result.windows.append({
                "window": w.to_dict(),
                "train_best": opt.best,
                "train_warnings": opt.warnings,
                "test": test_row,
                "status": "ok"})
        # parameter stability across windows
        if len(result.chosen_params) >= 2:
            unstable = self._param_instability(
                result.chosen_params, param_grid)
            if unstable:
                result.warnings.append(
                    "parameters chosen differently across windows: "
                    f"{unstable} — instability indicates "
                    "overfitting risk")
        # aggregate OOS metrics from concatenated OOS curve
        if oos_curves:
            from omar_backtest import evaluate_all
            # de-duplicate overlapping ts (keep last)
            merged: dict[str, str] = {}
            for ts, eq in oos_curves:
                merged[ts] = eq
            ordered = [merged[k] for k in sorted(merged)]
            result.oos_metrics = evaluate_all(
                [float(x) for x in ordered])
            result.oos_metrics["window_count"] = len(
                result.windows)
            result.oos_metrics["oos_only"] = True
        else:
            result.warnings.append(
                "no out-of-sample points — OOS metrics UNEVALUABLE")
            result.oos_metrics = {"oos_only": True,
                                  "unevaluable_reason":
                                  "no test-window observations"}
        if any(w["status"] != "ok" for w in result.windows):
            result.warnings.append(
                "some windows unevaluable — aggregate OOS covers "
                "only evaluable windows")
        return result

    @staticmethod
    def _param_instability(chosen: Sequence[Mapping[str, Any]],
                           grid: Mapping[str, Sequence[Any]]
                           ) -> list[str]:
        out: list[str] = []
        for key in grid:
            values = {str(c.get(key)) for c in chosen}
            if len(values) > 1:
                out.append(f"{key}→{sorted(values)}")
        return out
