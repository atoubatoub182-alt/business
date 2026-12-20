"""Risk & performance metrics — formulas documented, samples
guarded, UNEVALUABLE when insufficient.

Every metric documents: formula, input requirements, annualisation
assumption, limitations, and edge-case behaviour. With too few
observations the metric returns ``None`` with a reason — never a
misleading number. Historical metrics are not forecasts.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from math import sqrt
from typing import Any, Sequence

D = Decimal

# minimum samples per metric (documented, enforced)
MIN_SAMPLES = {
    "total_return": 2,
    "volatility": 21,
    "sharpe": 21,
    "sortino": 21,
    "calmar": 60,
    "max_drawdown": 2,
    "var": 60,
    "expected_shortfall": 60,
    "profit_factor": 1,
    "beta": 60,
    "correlation": 20,
    "cagr": 60,
}

TRADING_DAYS = 252
# floating-point tolerance: dispersion below this counts as zero
_EPS = 1e-12


@dataclass(frozen=True)
class Metric:
    """One metric result — value may be None (UNEVALUABLE)."""
    name: str
    value: float | None
    formula: str
    requirement: str
    annualisation: str = ""
    limitation: str = ""
    unevaluable_reason: str = ""

    @property
    def unevaluable(self) -> bool:
        return self.value is None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": None if self.value is None else round(
                self.value, 8),
            "formula": self.formula,
            "requirement": self.requirement,
            "annualisation": self.annualisation,
            "limitation": self.limitation,
            "unevaluable_reason": self.unevaluable_reason,
        }


def _uneval(name: str, formula: str, requirement: str,
            reason: str, *, annualisation: str = "",
            limitation: str = "") -> Metric:
    return Metric(name=name, value=None, formula=formula,
                  requirement=requirement,
                  annualisation=annualisation,
                  limitation=limitation,
                  unevaluable_reason=reason)


def _returns(equity_curve: Sequence[float]) -> list[float]:
    out: list[float] = []
    for i in range(1, len(equity_curve)):
        prev = equity_curve[i - 1]
        cur = equity_curve[i]
        if prev == 0:
            out.append(0.0)
        else:
            out.append(cur / prev - 1.0)
    return out


def total_return(equity_curve: Sequence[float]) -> Metric:
    f = "(end / start) - 1"
    req = "≥ 2 equity points"
    if len(equity_curve) < 2:
        return _uneval("total_return", f, req,
                       "fewer than 2 equity points")
    start = equity_curve[0]
    if start == 0:
        return _uneval("total_return", f, req,
                       "starting equity is zero")
    return Metric("total_return", equity_curve[-1] / start - 1.0,
                  f, req,
                  limitation="past performance, not a forecast")


def cagr(equity_curve: Sequence[float], *,
         periods_per_year: float = TRADING_DAYS) -> Metric:
    f = "(end/start)^(periods_per_year / n_periods) - 1"
    req = f"≥ {MIN_SAMPLES['cagr']} points + known frequency"
    n = len(equity_curve) - 1
    if n < MIN_SAMPLES["cagr"]:
        return _uneval("cagr", f, req,
                       f"only {n} periods (< {MIN_SAMPLES['cagr']})",
                       annualisation=f"{periods_per_year}/year")
    start, end = equity_curve[0], equity_curve[-1]
    if start <= 0 or end <= 0:
        return _uneval("cagr", f, req,
                       "non-positive equity (blow-up) — CAGR "
                       "undefined",
                       annualisation=f"{periods_per_year}/year")
    years = n / periods_per_year
    value = (end / start) ** (1.0 / years) - 1.0
    return Metric("cagr", value, f, req,
                  annualisation=f"{periods_per_year}/year",
                  limitation="assumes constant frequency; past "
                             "performance")


def volatility(returns: Sequence[float], *,
               annualisation: int = TRADING_DAYS) -> Metric:
    f = "stdev(returns) * sqrt(annualisation)"
    req = f"≥ {MIN_SAMPLES['volatility']} returns"
    if len(returns) < MIN_SAMPLES["volatility"]:
        return _uneval("volatility", f, req,
                       f"only {len(returns)} returns",
                       annualisation=f"sqrt({annualisation})")
    n = len(returns)
    mean = sum(returns) / n
    var = sum((r - mean) ** 2 for r in returns) / (n - 1)
    return Metric("volatility", sqrt(var) * sqrt(annualisation), f,
                  req, annualisation=f"sqrt({annualisation})",
                  limitation="historical volatility ≠ future risk")


def sharpe(returns: Sequence[float], *,
           risk_free: float = 0.0,
           annualisation: int = TRADING_DAYS) -> Metric:
    f = "(mean(r) - rf/periods) / stdev(r) * sqrt(periods)"
    req = f"≥ {MIN_SAMPLES['sharpe']} returns, stdev > 0"
    if len(returns) < MIN_SAMPLES["sharpe"]:
        return _uneval("sharpe", f, req,
                       f"only {len(returns)} returns",
                       annualisation=f"sqrt({annualisation})")
    n = len(returns)
    rf_per = risk_free / annualisation
    excess = [r - rf_per for r in returns]
    mean = sum(excess) / n
    var = sum((x - mean) ** 2 for x in excess) / (n - 1)
    sd = sqrt(var)
    if sd < _EPS:
        return _uneval("sharpe", f, req,
                       "zero dispersion — Sharpe undefined",
                       annualisation=f"sqrt({annualisation})")
    return Metric("sharpe", mean / sd * sqrt(annualisation), f, req,
                  annualisation=f"sqrt({annualisation})",
                  limitation="normality assumption; historical")


def sortino(returns: Sequence[float], *,
            risk_free: float = 0.0,
            annualisation: int = TRADING_DAYS) -> Metric:
    f = "(mean(r) - rf/p) / downside_stdev(r) * sqrt(p)"
    req = f"≥ {MIN_SAMPLES['sortino']} returns, downside > 0"
    if len(returns) < MIN_SAMPLES["sortino"]:
        return _uneval("sortino", f, req,
                       f"only {len(returns)} returns",
                       annualisation=f"sqrt({annualisation})")
    n = len(returns)
    rf_per = risk_free / annualisation
    excess = [r - rf_per for r in returns]
    mean = sum(excess) / n
    downside = [min(0.0, x) ** 2 for x in excess]
    dvar = sum(downside) / (n - 1)
    if dvar < _EPS:
        return _uneval("sortino", f, req,
                       "no downside observations — undefined",
                       annualisation=f"sqrt({annualisation})")
    return Metric("sortino", mean / sqrt(dvar) * sqrt(annualisation),
                  f, req, annualisation=f"sqrt({annualisation})",
                  limitation="historical; penalises downside only")


def max_drawdown(equity_curve: Sequence[float]
                 ) -> tuple[Metric, int]:
    """Returns (metric, longest drawdown duration in periods)."""
    f = "min(equity / running_peak - 1)"
    req = "≥ 2 equity points"
    if len(equity_curve) < 2:
        return (_uneval("max_drawdown", f, req,
                        "fewer than 2 equity points"), 0)
    peak = equity_curve[0]
    mdd = 0.0
    longest = 0
    dur = 0
    for v in equity_curve:
        peak = max(peak, v)
        if peak > 0:
            dd = v / peak - 1.0
            mdd = min(mdd, dd)
        if v < peak:
            dur += 1
            longest = max(longest, dur)
        else:
            dur = 0
    return (Metric("max_drawdown", mdd, f, req,
                   limitation="path-dependent; historical"),
            longest)


def calmar(equity_curve: Sequence[float], *,
           periods_per_year: float = TRADING_DAYS) -> Metric:
    f = "cagr / |max_drawdown|"
    req = (f"≥ {MIN_SAMPLES['calmar']} points, mdd < 0")
    if len(equity_curve) < MIN_SAMPLES["calmar"]:
        return _uneval("calmar", f, req,
                       f"only {len(equity_curve) - 1} periods")
    c = cagr(equity_curve, periods_per_year=periods_per_year)
    mdd, _ = max_drawdown(equity_curve)
    if c.value is None:
        return _uneval("calmar", f, req,
                       f"cagr unevaluable: {c.unevaluable_reason}")
    if mdd.value is None or mdd.value == 0:
        return _uneval("calmar", f, req,
                       "no drawdown observed")
    return Metric("calmar", c.value / abs(mdd.value), f, req,
                  limitation="sensitive to one worst drawdown")


def profit_factor(returns: Sequence[float]) -> Metric:
    f = "sum(positive returns) / |sum(negative returns)|"
    req = "≥ 1 return, both sides present"
    if not returns:
        return _uneval("profit_factor", f, req, "no returns")
    gains = sum(r for r in returns if r > 0)
    losses = sum(r for r in returns if r < 0)
    if losses == 0:
        if gains == 0:
            return _uneval("profit_factor", f, req,
                           "no gains and no losses")
        return Metric("profit_factor", float("inf"), f, req,
                      limitation="infinite — no losing periods")
    return Metric("profit_factor", gains / abs(losses), f, req,
                  limitation="ignores size of winning streaks")


def win_stats(returns: Sequence[float]) -> dict[str, Any]:
    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r < 0]
    n = len(returns)
    return {
        "trades": n,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": (len(wins) / n) if n else None,
        "avg_gain": (sum(wins) / len(wins)) if wins else None,
        "avg_loss": (sum(losses) / len(losses)) if losses else None,
        "note": "unevaluable win_rate with 0 observations"
        if n == 0 else "",
    }


def historical_var(returns: Sequence[float],
                   confidence: float = 0.95) -> Metric:
    f = f"-percentile(returns, {100 * (1 - confidence):.0f})"
    req = f"≥ {MIN_SAMPLES['var']} returns"
    if len(returns) < MIN_SAMPLES["var"]:
        return _uneval("historical_var", f, req,
                       f"only {len(returns)} returns",
                       limitation="historical, not a worst-case "
                                  "bound")
    ordered = sorted(returns)
    idx = int((1 - confidence) * len(ordered))
    idx = min(max(idx, 0), len(ordered) - 1)
    return Metric("historical_var", -ordered[idx], f, req,
                  limitation="historical window only; not a "
                             "guarantee")


def expected_shortfall(returns: Sequence[float],
                       confidence: float = 0.95) -> Metric:
    f = f"-mean(returns ≤ -VaR{int(confidence * 100)})"
    req = f"≥ {MIN_SAMPLES['expected_shortfall']} returns"
    if len(returns) < MIN_SAMPLES["expected_shortfall"]:
        return _uneval("expected_shortfall", f, req,
                       f"only {len(returns)} returns")
    var = historical_var(returns, confidence)
    if var.value is None:
        return _uneval("expected_shortfall", f, req,
                       f"VaR unevaluable: {var.unevaluable_reason}")
    tail = [r for r in returns if r <= -var.value]
    if not tail:
        return _uneval("expected_shortfall", f, req,
                       "no observations beyond VaR")
    return Metric("expected_shortfall",
                  -(sum(tail) / len(tail)), f, req,
                  limitation="conditional historical tail")


def beta(returns: Sequence[float],
         bench_returns: Sequence[float]) -> Metric:
    f = "cov(r, rb) / var(rb)"
    req = f"≥ {MIN_SAMPLES['beta']} paired returns, var(rb) > 0"
    if len(returns) != len(bench_returns):
        return _uneval("beta", f, req,
                       "return series length mismatch")
    n = len(returns)
    if n < MIN_SAMPLES["beta"]:
        return _uneval("beta", f, req, f"only {n} pairs")
    mr = sum(returns) / n
    mb = sum(bench_returns) / n
    cov = sum((a - mr) * (b - mb)
              for a, b in zip(returns, bench_returns)) / (n - 1)
    var = sum((b - mb) ** 2 for b in bench_returns) / (n - 1)
    if var < _EPS:
        return _uneval("beta", f, req,
                       "benchmark has zero variance")
    return Metric("beta", cov / var, f, req,
                  limitation="linear co-movement only")


def correlation(a: Sequence[float],
                b: Sequence[float]) -> Metric:
    f = "cov(a, b) / (stdev(a) * stdev(b))"
    req = f"≥ {MIN_SAMPLES['correlation']} paired observations"
    if len(a) != len(b) or len(a) < MIN_SAMPLES["correlation"]:
        return _uneval("correlation", f, req,
                       "insufficient or mismatched pairs")
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    cov = sum((x - ma) * (y - mb)
              for x, y in zip(a, b)) / (n - 1)
    va = sum((x - ma) ** 2 for x in a) / (n - 1)
    vb = sum((y - mb) ** 2 for y in b) / (n - 1)
    if va < _EPS or vb < _EPS:
        return _uneval("correlation", f, req,
                       "zero variance in a series")
    val = cov / (sqrt(va) * sqrt(vb))
    return Metric("correlation", val, f, req,
                  limitation="historical association — NOT causation, "
                             "NOT stable by necessity")


def downside_deviation(returns: Sequence[float], *,
                       annualisation: int = TRADING_DAYS
                       ) -> Metric:
    f = "sqrt(mean(min(r - target, 0)^2)) * sqrt(p)"
    req = f"≥ {MIN_SAMPLES['sortino']} returns"
    if len(returns) < MIN_SAMPLES["sortino"]:
        return _uneval("downside_deviation", f, req,
                       f"only {len(returns)} returns",
                       annualisation=f"sqrt({annualisation})")
    n = len(returns)
    dvar = sum(min(r, 0.0) ** 2 for r in returns) / n
    if dvar < _EPS:
        return _uneval("downside_deviation", f, req,
                       "no negative returns",
                       annualisation=f"sqrt({annualisation})")
    return Metric("downside_deviation",
                  sqrt(dvar) * sqrt(annualisation), f, req,
                  annualisation=f"sqrt({annualisation})")


def evaluate_all(equity_curve: Sequence[float],
                 *, risk_free: float = 0.0,
                 benchmark: Sequence[float] | None = None,
                 periods_per_year: float = TRADING_DAYS
                 ) -> dict[str, Any]:
    """Full metric suite over an equity curve (daily periods)."""
    curve = [float(x) for x in equity_curve]
    rets = _returns(curve)
    mdd, mdd_dur = max_drawdown(curve)
    out: dict[str, Any] = {
        "total_return": total_return(curve).to_dict(),
        "cagr": cagr(curve,
                     periods_per_year=periods_per_year).to_dict(),
        "volatility": volatility(rets, annualisation=int(
            periods_per_year)).to_dict(),
        "sharpe": sharpe(rets, risk_free=risk_free,
                         annualisation=int(periods_per_year)
                         ).to_dict(),
        "sortino": sortino(rets, risk_free=risk_free,
                           annualisation=int(periods_per_year)
                           ).to_dict(),
        "max_drawdown": mdd.to_dict(),
        "max_drawdown_duration_periods": mdd_dur,
        "calmar": calmar(curve,
                         periods_per_year=periods_per_year).to_dict(),
        "profit_factor": profit_factor(rets).to_dict(),
        "historical_var": historical_var(rets).to_dict(),
        "expected_shortfall": expected_shortfall(rets).to_dict(),
        "win_stats": win_stats(rets),
        "downside_deviation": downside_deviation(
            rets, annualisation=int(periods_per_year)).to_dict(),
        "sample_size": len(curve),
        "disclaimer": "historical metrics — not predictions or "
                      "guarantees of future outcomes",
    }
    if benchmark is not None and len(benchmark) == len(curve):
        brets = _returns([float(x) for x in benchmark])
        if len(brets) == len(rets):
            out["beta"] = beta(rets, brets).to_dict()
            out["benchmark_correlation"] = correlation(
                rets, brets).to_dict()
    return out
