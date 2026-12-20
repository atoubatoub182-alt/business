"""Bounded Monte Carlo & stress simulation — deterministic seeds.

Methods:

* **block bootstrap** of historical returns (preserves short-range
  dependence; block length explicit)
* **scenario perturbation** of an equity curve (cost deltas,
  volatility scaling, shock days)

Bounds: samples ≤ 5000, series length ≤ 5000, explicit seed →
bit-identical reruns. Output includes distribution percentiles +
assumptions + sample limitations. Monte Carlo output is a
*sensitivity illustration*, NOT a probability guarantee.
"""

from __future__ import annotations

import random
import math
from dataclasses import dataclass, field
from typing import Any, Sequence

from omar_quant.errors import BoundsError, QuantError


class MonteCarloError(QuantError):
    pass


MAX_SAMPLES = 5000
MAX_SERIES = 5000


@dataclass
class MonteCarloResult:
    method: str
    seed: int
    samples: int
    block_length: int
    statistics: dict[str, Any] = field(default_factory=dict)
    percentiles: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": self.method, "seed": self.seed,
            "samples": self.samples,
            "block_length": self.block_length,
            "statistics": self.statistics,
            "percentiles": self.percentiles,
            "warnings": list(self.warnings),
            "assumptions": list(self.assumptions),
            "disclaimer": (
                "illustrative resampling of HISTORY — not a "
                "probability guarantee, not a forecast; tails "
                "outside the sample cannot appear"),
        }


def _percentile(sorted_vals: Sequence[float], p: float) -> float:
    if not sorted_vals:
        return float("nan")
    k = (len(sorted_vals) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = k - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def _curve_stats(curve: Sequence[float]) -> dict[str, float]:
    start, end = curve[0], curve[-1]
    peak = start
    mdd = 0.0
    for v in curve:
        peak = max(peak, v)
        if peak > 0:
            mdd = min(mdd, v / peak - 1.0)
    total = (end / start - 1.0) if start else float("nan")
    return {"total_return": total, "max_drawdown": mdd,
            "terminal": end}


def _equity_curve(values: Sequence[float], *, minimum: int) -> list[float]:
    if len(values) < minimum or len(values) > MAX_SERIES:
        raise MonteCarloError(f"curve length must be in [{minimum}, {MAX_SERIES}]")
    curve = [float(value) for value in values]
    if any(not math.isfinite(value) or value <= 0 for value in curve):
        raise MonteCarloError("equity values must be finite and positive")
    return curve


def _compound(equity: float, period_return: float) -> float:
    if not math.isfinite(period_return) or period_return < -1:
        raise MonteCarloError("scenario return must be finite and at least -100%")
    result = equity * (1.0 + period_return)
    if not math.isfinite(result):
        raise MonteCarloError("scenario equity overflow")
    return result


class MonteCarloService:
    def bootstrap_returns(self, returns: Sequence[float], *,
                          samples: int = 1000, seed: int = 42,
                          block_length: int = 5,
                          initial_equity: float = 100_000.0
                          ) -> MonteCarloResult:
        """Block bootstrap of a return series → distribution of
        terminal equity and max drawdown."""
        if samples < 1 or samples > MAX_SAMPLES:
            raise BoundsError(
                f"samples must be in [1, {MAX_SAMPLES}]")
        if len(returns) < 5:
            raise MonteCarloError(
                "need ≥ 5 returns to resample")
        if len(returns) > MAX_SERIES:
            raise BoundsError(
                f"series exceeds {MAX_SERIES} observations")
        if block_length < 1 or block_length > len(returns):
            raise MonteCarloError(
                "block_length must be in [1, len(returns)]")
        if not math.isfinite(initial_equity) or initial_equity <= 0:
            raise MonteCarloError("initial equity must be finite and positive")
        if any(not math.isfinite(r) or r < -1 for r in returns):
            raise MonteCarloError("returns must be finite and no less than -100%")
        rng = random.Random(seed)
        n = len(returns)
        terminals: list[float] = []
        mdds: list[float] = []
        for _ in range(samples):
            eq = initial_equity
            peak = initial_equity
            mdd = 0.0
            drawn = 0
            while drawn < n:
                start = rng.randrange(n)
                for j in range(block_length):
                    if drawn >= n:
                        break
                    r = returns[(start + j) % n]
                    eq = _compound(eq, r)
                    peak = max(peak, eq)
                    if peak > 0:
                        mdd = min(mdd, eq / peak - 1.0)
                    drawn += 1
            terminals.append(eq)
            mdds.append(mdd)
        st = sorted(terminals)
        ds = sorted(mdds)
        warnings: list[str] = []
        if samples < 200:
            warnings.append(
                f"only {samples} samples — tail percentiles are "
                "coarse")
        return MonteCarloResult(
            method="block_bootstrap", seed=seed, samples=samples,
            block_length=block_length,
            statistics={
                "terminal_mean": sum(x / samples for x in terminals),
                "terminal_min": st[0], "terminal_max": st[-1],
                "mdd_mean": sum(mdds) / samples,
                "mdd_worst": ds[0],
                "prob_terminal_below_start": sum(
                    1 for t in terminals
                    if t < initial_equity) / samples,
            },
            percentiles={
                "terminal_p5": _percentile(st, 0.05),
                "terminal_p25": _percentile(st, 0.25),
                "terminal_p50": _percentile(st, 0.50),
                "terminal_p75": _percentile(st, 0.75),
                "terminal_p95": _percentile(st, 0.95),
                "mdd_p5": _percentile(ds, 0.05),
                "mdd_p50": _percentile(ds, 0.50),
            },
            warnings=warnings,
            assumptions=[
                f"returns resampled in blocks of {block_length} "
                "(dependence preserved within blocks only)",
                f"seed={seed} → deterministic",
                "historical distribution is the only source — "
                "unseen regimes cannot be produced",
            ])

    def scenario_perturb(self, equity_curve: Sequence[float], *,
                         cost_delta_bps: float = 0.0,
                         vol_multiplier: float = 1.0,
                         shock_return: float | None = None,
                         shock_at: int | None = None,
                         samples: int = 500, seed: int = 7
                         ) -> MonteCarloResult:
        """Deterministic + seeded scenario analysis on a curve."""
        if samples < 1 or samples > MAX_SAMPLES:
            raise BoundsError(
                f"samples must be in [1, {MAX_SAMPLES}]")
        if len(equity_curve) < 5 or len(equity_curve) > MAX_SERIES:
            raise MonteCarloError(
                f"curve length must be in [5, {MAX_SERIES}]")
        if not math.isfinite(vol_multiplier) or vol_multiplier <= 0 or vol_multiplier > 10:
            raise MonteCarloError(
                "vol_multiplier must be in (0, 10]")
        if not math.isfinite(cost_delta_bps) or cost_delta_bps < 0:
            raise MonteCarloError("cost delta must be finite and non-negative")
        if (shock_return is None) != (shock_at is None):
            raise MonteCarloError("shock return and index must be provided together")
        if shock_return is not None and (not math.isfinite(shock_return) or shock_return < -1):
            raise MonteCarloError("shock return must be finite and at least -100%")
        base = _equity_curve(equity_curve, minimum=5)
        if shock_at is not None and (not isinstance(shock_at, int) or not 0 <= shock_at < len(base) - 1):
            raise MonteCarloError("shock index outside curve")
        rng = random.Random(seed)
        returns = [base[i] / base[i - 1] - 1.0
                   for i in range(1, len(base))]
        if not returns:
            raise MonteCarloError("curve produced no returns")
        cost_per = cost_delta_bps / 10_000.0
        terminals: list[float] = []
        mdds: list[float] = []
        for _ in range(samples):
            eq = base[0]
            peak = eq
            mdd = 0.0
            for i, r in enumerate(returns):
                # resample direction-preserving perturbation
                noise = rng.gauss(0.0, abs(r)) * (
                    vol_multiplier - 1.0)
                rr = r * vol_multiplier + noise - cost_per
                if shock_return is not None and shock_at is not None \
                        and i == shock_at:
                    rr += shock_return
                eq = _compound(eq, rr)
                peak = max(peak, eq)
                if peak > 0:
                    mdd = min(mdd, eq / peak - 1.0)
            terminals.append(eq)
            mdds.append(mdd)
        st = sorted(terminals)
        ds = sorted(mdds)
        assumptions = [
            f"cost delta {cost_delta_bps} bps per period",
            f"volatility multiplier {vol_multiplier}×",
            f"seed={seed} → deterministic",
        ]
        if shock_return is not None:
            assumptions.append(
                f"single shock {shock_return:+.2%} at period "
                f"{shock_at}")
        return MonteCarloResult(
            method="scenario_perturb", seed=seed,
            samples=samples, block_length=0,
            statistics={
                "terminal_mean": sum(x / samples for x in terminals),
                "terminal_min": st[0], "terminal_max": st[-1],
                "mdd_worst": ds[0],
                "mdd_mean": sum(mdds) / samples,
            },
            percentiles={
                "terminal_p5": _percentile(st, 0.05),
                "terminal_p50": _percentile(st, 0.50),
                "terminal_p95": _percentile(st, 0.95),
                "mdd_p5": _percentile(ds, 0.05),
            },
            warnings=[] if samples >= 200 else [
                f"only {samples} samples — tails are coarse"],
            assumptions=assumptions)

    def cost_sensitivity(self, equity_curve: Sequence[float],
                         *, cost_bps_grid: Sequence[float],
                         ) -> dict[str, Any]:
        """Revalue a curve under increasing per-period costs
        (deterministic, no RNG)."""
        if len(cost_bps_grid) > 11:
            raise BoundsError("cost grid capped at 11 points")
        base = _equity_curve(equity_curve, minimum=2)
        if any(not math.isfinite(bps) or bps < 0 for bps in cost_bps_grid):
            raise MonteCarloError("costs must be finite and non-negative")
        out: list[dict[str, Any]] = []
        for bps in cost_bps_grid:
            eq = base[0]
            for i in range(1, len(base)):
                r = base[i] / base[i - 1] - 1.0
                eq = _compound(eq, r - bps / 10_000.0)
            out.append({"cost_bps": bps, "terminal_equity": eq,
                        "total_return": eq / base[0] - 1.0})
        return {"rows": out,
                "note": "costs compound per period — small bps "
                        "differences compound materially",
                "disclaimer": "sensitivity illustration only"}
