"""Valuation models — DCF, relative, dividend, scenario and
sensitivity analysis with assumptions never hidden.

All inputs/outputs Decimal; every report echoes the full
assumption set used (the caller can always reproduce the number).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping, Sequence

from .errors import ValuationError

D = Decimal
Q = D("0.0001")


def _d(value: Any, name: str) -> Decimal:
    if isinstance(value, Decimal):
        return value
    try:
        return D(str(value))
    except Exception as exc:                 # noqa: BLE001
        raise ValuationError(
            f"assumption '{name}' is not numeric",
            context={"name": name, "value": str(value)[:40]}) from exc


class ValuationService:
    # ---------------------------------------------------------------- dcf
    def dcf(self, instrument_id: str, assumptions: Mapping[str, Any]
            ) -> dict[str, Any]:
        """Discounted cash flow.

        Required assumptions:
          - wacc: discount rate (Decimal, e.g. 0.09)
          - fcf0: current-year free cash flow
          - growth: explicit near-term growth rate
          - years: projection horizon (int >= 1)
          - terminal: {"method": "gordon"|"exit_multiple",
                       "growth": g (gordon) or "multiple": x,
                       "exit_metric_value": ebitda/FCF for multiple}
          - net_debt, shares: equity bridge
        Optional: price (for margin of safety), tax_rate, notes.
        Explicit-stage projections: pass "fcfs": [y1..yn] instead of
        fcf0/growth (they are then used verbatim — no hidden model).
        """
        a = dict(assumptions)
        wacc = _d(a.get("wacc"), "wacc")
        if wacc <= 0:
            raise ValuationError("wacc must be positive")
        years = int(a.get("years", 5))
        if years < 1 or years > 50:
            raise ValuationError("years must be in [1, 50]")

        warnings: list[str] = []
        if "fcfs" in a:
            fcfs = [_d(x, f"fcfs[{i}]")
                    for i, x in enumerate(a["fcfs"])]
            if len(fcfs) != years:
                raise ValuationError(
                    "fcfs length must equal years",
                    context={"len": len(fcfs), "years": years})
        else:
            fcf0 = _d(a.get("fcf0"), "fcf0")
            growth = _d(a.get("growth", 0), "growth")
            fcfs = [fcf0 * (D(1) + growth) ** t
                    for t in range(1, years + 1)]

        # discounting
        pv = D(0)
        pv_rows: list[dict[str, str]] = []
        for t, f in enumerate(fcfs, start=1):
            df = (D(1) + wacc) ** t
            this_pv = f / df
            pv += this_pv
            pv_rows.append({"year": str(t), "fcf": str(f.quantize(Q)),
                            "discount_factor": str(df.quantize(Q)),
                            "present_value": str(this_pv.quantize(Q))})

        # terminal value
        term = a.get("terminal") or {}
        method = str(term.get("method", "gordon"))
        if method == "gordon":
            g = _d(term.get("growth", 0), "terminal.growth")
            if g >= wacc:
                raise ValuationError(
                    "terminal growth must be below wacc",
                    context={"growth": str(g), "wacc": str(wacc)})
            tv = fcfs[-1] * (D(1) + g) / (wacc - g)
        elif method == "exit_multiple":
            mult = _d(term.get("multiple"), "terminal.multiple")
            metric = _d(term.get("exit_metric_value"),
                        "terminal.exit_metric_value")
            tv = mult * metric
        else:
            raise ValuationError(
                "unknown terminal method",
                context={"method": method})
        tv_df = (D(1) + wacc) ** years
        pv_tv = tv / tv_df
        enterprise = pv + pv_tv

        net_debt = _d(a.get("net_debt", 0), "net_debt")
        shares = _d(a.get("shares", 0), "shares")
        if shares <= 0:
            raise ValuationError("shares must be positive")
        equity = enterprise - net_debt
        per_share = equity / shares

        result: dict[str, Any] = {
            "kind": "dcf", "instrument_id": instrument_id,
            "assumptions": {k: str(v) for k, v in a.items()},
            "pv_explicit": str(pv.quantize(Q)),
            "terminal_value": str(tv.quantize(Q)),
            "pv_terminal": str(pv_tv.quantize(Q)),
            "enterprise_value": str(enterprise.quantize(Q)),
            "equity_value": str(equity.quantize(Q)),
            "intrinsic_value_per_share": str(per_share.quantize(Q)),
            "terminal_method": method,
            "pv_schedule": pv_rows,
            "warnings": warnings,
        }
        if "price" in a and a["price"] not in (None, ""):
            price = _d(a["price"], "price")
            result["market_price"] = str(price.quantize(Q))
            if per_share > 0:
                mos = (per_share - price) / per_share
                result["margin_of_safety"] = str(mos.quantize(Q))
        if pv_tv / enterprise > D("0.75") if enterprise else False:
            warnings.append(
                "terminal value exceeds 75% of enterprise value — "
                "result is highly terminal-sensitive")
        if method == "gordon" and a.get("fcf0"):
            pass
        result["warnings"] = warnings
        return result

    # ------------------------------------------------------ scenarios
    def scenarios(self, instrument_id: str,
                  cases: Mapping[str, Mapping[str, Any]],
                  *, price: Any = None) -> dict[str, Any]:
        """Run one DCF per named case; aggregate min/base/max."""
        if not cases:
            raise ValuationError("no scenarios provided")
        out: dict[str, Any] = {
            "kind": "scenarios", "instrument_id": instrument_id,
            "scenarios": {}, "warnings": []}
        values: list[Decimal] = []
        for name, assump in cases.items():
            a = dict(assump)
            if price is not None and "price" not in a:
                a["price"] = price
            res = self.dcf(instrument_id, a)
            out["scenarios"][name] = res
            values.append(D(res["intrinsic_value_per_share"]))
        out["min_per_share"] = str(min(values).quantize(Q))
        out["max_per_share"] = str(max(values).quantize(Q))
        out["range_per_share"] = str((max(values) - min(values))
                                     .quantize(Q))
        if price is not None:
            p = _d(price, "price")
            out["price_in_range"] = bool(min(values) <= p <= max(values))
        return out

    # ---------------------------------------------------- sensitivity
    def sensitivity(self, base: Mapping[str, Any], *,
                    wacc_values: Sequence[Any],
                    terminal_growth_values: Sequence[Any]
                    ) -> dict[str, Any]:
        """Grid of intrinsic value per share over wacc × terminal
        growth (gordon only). Raises if any cell violates
        growth >= wacc (never silently clips)."""
        rows: list[dict[str, Any]] = []
        for g in terminal_growth_values:
            row: dict[str, Any] = {"terminal_growth": str(_d(g, "g"))}
            for w in wacc_values:
                wd, gd = _d(w, "wacc"), _d(g, "g")
                if gd >= wd:
                    raise ValuationError(
                        "terminal growth must be below wacc for "
                        "every sensitivity cell",
                        context={"wacc": str(wd), "growth": str(gd)})
                a = dict(base)
                a["wacc"] = wd
                term = dict(a.get("terminal") or {})
                term["method"] = "gordon"
                term["growth"] = gd
                a["terminal"] = term
                res = self.dcf(str(a.get("instrument_id", "")), a)
                row[f"wacc_{wd}"] = res["intrinsic_value_per_share"]
            rows.append(row)
        return {"kind": "sensitivity", "rows": rows,
                "assumptions_base": {k: str(v) for k, v in
                                     base.items()}}

    # ------------------------------------------------------- relative
    def relative(self, instrument_id: str, *, metric_value: Any,
                 peers: Sequence[Mapping[str, Any]],
                 metric: str = "eps") -> dict[str, Any]:
        """Relative valuation: implied value = metric × peer
        multiple statistics (mean/median/min/max). Peer multiples
        are listed individually — no hidden averaging."""
        if not peers:
            raise ValuationError("no peer multiples provided")
        mv = _d(metric_value, "metric_value")
        pairs = sorted(
            ( _d(p["multiple"], "peer.multiple"),
              p.get("name", "")) for p in peers)
        multiples = [m for m, _ in pairs]
        n = len(multiples)
        mean = sum(multiples) / n
        median = (multiples[n // 2] if n % 2 else
                  (multiples[n // 2 - 1] + multiples[n // 2]) / 2)
        return {
            "kind": "relative", "instrument_id": instrument_id,
            "metric": metric, "metric_value": str(mv),
            "peers": [{"name": name, "multiple": str(m)}
                      for m, name in pairs],
            "mean_multiple": str(mean.quantize(Q)),
            "median_multiple": str(median.quantize(Q)),
            "min_multiple": str(multiples[0].quantize(Q)),
            "max_multiple": str(multiples[-1].quantize(Q)),
            "implied_mean": str((mv * mean).quantize(Q)),
            "implied_median": str((mv * median).quantize(Q)),
            "implied_min": str((mv * multiples[0]).quantize(Q)),
            "implied_max": str((mv * multiples[-1]).quantize(Q)),
            "warnings": ["peer multiples are observational — "
                         "differences in growth/risk are NOT "
                         "adjusted here (documented, not hidden)"],
        }

    # -------------------------------------------------------- dividend
    def dividend(self, instrument_id: str, *, dps: Any,
                 required_return: Any, growth: Any) -> dict[str, Any]:
        """Gordon growth: value = dps / (r - g). Raises when r <= g
        (model undefined) instead of returning a fantasy number."""
        d_v = _d(dps, "dps")
        r = _d(required_return, "required_return")
        g = _d(growth, "growth")
        warnings: list[str] = []
        if r <= g:
            raise ValuationError(
                "required return must exceed growth (Gordon model "
                "undefined otherwise)",
                context={"required_return": str(r), "growth": str(g)})
        value = d_v / (r - g)
        if d_v <= 0:
            warnings.append("non-positive dividend — value is "
                            "theoretical only")
        return {
            "kind": "dividend", "instrument_id": instrument_id,
            "assumptions": {"dps": str(d_v), "required_return": str(r),
                            "growth": str(g)},
            "value_per_share": str(value.quantize(Q)),
            "formula": "dps / (required_return - growth)",
            "warnings": warnings,
        }
