"""Fundamental analysis — explicit formulas over Decimal inputs.

Every metric reports the formula and inputs used; missing inputs
make a metric UNEVALUABLE (reported as missing), never zero.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

D = Decimal


class FundamentalReport:
    def __init__(self, instrument_id: str,
                 metrics: dict[str, dict[str, Any]],
                 missing: dict[str, list[str]],
                 scaled_to: int) -> None:
        self.instrument_id = instrument_id
        self.metrics = metrics          # name -> {value, formula, inputs}
        self.missing = missing          # name -> missing input names
        self.scaled_to = scaled_to

    @property
    def computable(self) -> list[str]:
        return sorted(self.metrics)

    @property
    def unevaluable(self) -> list[str]:
        return sorted(self.missing)

    def value(self, name: str) -> Decimal | None:
        m = self.metrics.get(name)
        return m["value"] if m else None

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "kind": "fundamental",
            "metrics": {k: {"value": str(v["value"]),
                            "formula": v["formula"],
                            "inputs": {i: str(x) for i, x in
                                       v["inputs"].items()}}
                        for k, v in self.metrics.items()},
            "missing": self.missing,
            "completeness": round(
                len(self.metrics) /
                max(1, len(self.metrics) + len(self.missing)), 4),
            "scaled_to": self.scaled_to,
        }


def _d(value: Any, name: str, out: dict[str, Decimal],
       inputs: dict[str, Decimal], required: list[str]) -> bool:
    """Parse one input; record missing/unparseable instead of raising."""
    if name in out:
        return True
    if value is None or value == "":
        return False
    try:
        dv = D(str(value))
    except (InvalidOperation, ValueError):
        return False
    out[name] = dv
    inputs[name] = dv
    return True


class FundamentalService:
    #: ratio metrics reported in raw form (not scaled)
    RATIOS = {
        "gross_margin", "operating_margin", "net_margin", "roe", "roa",
        "roic", "current_ratio", "quick_ratio", "debt_to_equity",
        "debt_to_assets", "interest_coverage", "payout_ratio",
        "fcf_yield", "revenue_growth", "earnings_growth",
    }

    def compute(self, instrument_id: str, raw: Mapping[str, Any], *,
                scale_to: int = 1_000_000_000) -> FundamentalReport:
        """Compute all metrics derivable from ``raw``.

        ``raw`` keys (all decimal-convertible): revenue, cogs,
        gross_profit, operating_income, net_income, ebit, ebitda,
        d_and_a, tax_rate, interest_expense, total_debt, equity,
        cash, current_assets, current_liabilities, inventory,
        total_assets, total_liabilities, operating_cash_flow, capex,
        shares_basic, shares_diluted, preferred_dividends,
        dividends_paid, market_cap, price, eps,
        revenue_prior, net_income_prior, book_equity_prior.
        """
        vals: dict[str, Decimal] = {}
        inputs: dict[str, Decimal] = {}
        for k, v in dict(raw).items():
            _d(v, k, vals, inputs, [])
        metrics: dict[str, dict[str, Any]] = {}
        missing: dict[str, list[str]] = {}

        def put(name: str, formula: str, value: Decimal | None,
                needed: list[str]) -> None:
            if value is None:
                missing[name] = [n for n in needed if n not in vals]
            else:
                metrics[name] = {
                    "value": value,
                    "formula": formula,
                    "inputs": {n: vals[n] for n in needed if n in vals},
                }

        def div(num: str, den: str, formula: str, name: str,
                scale: bool = False) -> None:
            if num in vals and den in vals and vals[den] != 0:
                v = vals[num] / vals[den]
                if scale and name not in self.RATIOS:
                    pass
                put(name, formula, v, [num, den])
            else:
                missing[name] = [n for n in (num, den) if n not in vals] \
                    or [f"{den}==0"]

        # ---- margins ----
        if "gross_profit" not in vals and "revenue" in vals \
                and "cogs" in vals:
            vals["gross_profit"] = vals["revenue"] - vals["cogs"]
        div("gross_profit", "revenue", "gross_profit / revenue",
            "gross_margin")
        div("operating_income", "revenue",
            "operating_income / revenue", "operating_margin")
        div("net_income", "revenue", "net_income / revenue", "net_margin")

        # ---- returns ----
        roe_den = vals.get("equity") or vals.get("book_equity_prior")
        if "net_income" in vals and roe_den:
            put("roe", "net_income / equity", vals["net_income"] / roe_den,
                ["net_income", "equity"])
        else:
            missing["roe"] = [n for n in ("net_income", "equity")
                              if n not in vals]
        div("net_income", "total_assets", "net_income / total_assets",
            "roa")
        if "ebit" in vals and "tax_rate" in vals and "total_debt" in vals \
                and "equity" in vals and "cash" in vals:
            nopat = vals["ebit"] * (D(1) - vals["tax_rate"])
            ic = vals["total_debt"] + vals["equity"] - vals["cash"]
            if ic != 0:
                put("roic", "ebit*(1-tax_rate) / "
                    "(total_debt + equity - cash)", nopat / ic,
                    ["ebit", "tax_rate", "total_debt", "equity", "cash"])
            else:
                missing["roic"] = ["invested_capital==0"]
        else:
            missing["roic"] = [n for n in ("ebit", "tax_rate",
                                           "total_debt", "equity", "cash")
                               if n not in vals]

        # ---- liquidity ----
        div("current_assets", "current_liabilities",
            "current_assets / current_liabilities", "current_ratio")
        if "current_assets" in vals and "current_liabilities" in vals \
                and vals["current_liabilities"]:
            inv = vals.get("inventory", D(0))
            put("quick_ratio",
                "(current_assets - inventory) / current_liabilities",
                (vals["current_assets"] - inv)
                / vals["current_liabilities"],
                ["current_assets", "inventory"])
        else:
            missing["quick_ratio"] = [n for n in (
                "current_assets", "current_liabilities") if n not in vals]

        # ---- leverage ----
        div("total_debt", "equity", "total_debt / equity",
            "debt_to_equity")
        div("total_debt", "total_assets", "total_debt / total_assets",
            "debt_to_assets")
        if "ebit" in vals and "interest_expense" in vals:
            if vals["interest_expense"] != 0:
                put("interest_coverage", "ebit / interest_expense",
                    vals["ebit"] / vals["interest_expense"],
                    ["ebit", "interest_expense"])
            else:
                missing["interest_coverage"] = ["interest_expense==0"]
        else:
            missing["interest_coverage"] = [n for n in
                                            ("ebit", "interest_expense")
                                            if n not in vals]

        # ---- cash flow ----
        if "operating_cash_flow" in vals and "capex" in vals:
            put("free_cash_flow",
                "operating_cash_flow - capex",
                vals["operating_cash_flow"] - vals["capex"],
                ["operating_cash_flow", "capex"])
        else:
            missing["free_cash_flow"] = [n for n in (
                "operating_cash_flow", "capex") if n not in vals]
        if "free_cash_flow" in metrics and "market_cap" in vals \
                and vals["market_cap"]:
            put("fcf_yield", "free_cash_flow / market_cap",
                metrics["free_cash_flow"]["value"] / vals["market_cap"],
                ["free_cash_flow", "market_cap"])
        else:
            missing["fcf_yield"] = [n for n in ("free_cash_flow",
                                                "market_cap")
                                    if n not in vals]
        div("dividends_paid", "net_income",
            "dividends_paid / net_income", "payout_ratio")

        # ---- per share ----
        if "net_income" in vals and "shares_basic" in vals \
                and vals["shares_basic"]:
            pref = vals.get("preferred_dividends", D(0))
            put("eps", "(net_income - preferred_dividends) / shares_basic",
                (vals["net_income"] - pref) / vals["shares_basic"],
                ["net_income", "shares_basic"])
        else:
            missing["eps"] = [n for n in ("net_income", "shares_basic")
                              if n not in vals]
        if "total_assets" in vals and "total_liabilities" in vals \
                and "shares_basic" in vals and vals["shares_basic"]:
            bv = (vals["total_assets"] - vals["total_liabilities"]
                  - vals.get("preferred_dividends", D(0)))
            put("book_value_per_share",
                "(total_assets - total_liabilities - preferred) "
                "/ shares_basic", bv / vals["shares_basic"],
                ["total_assets", "total_liabilities", "shares_basic"])
        else:
            missing["book_value_per_share"] = [n for n in (
                "total_assets", "total_liabilities", "shares_basic")
                if n not in vals]

        # ---- growth ----
        if "revenue" in vals and "revenue_prior" in vals \
                and vals["revenue_prior"]:
            put("revenue_growth",
                "(revenue - revenue_prior) / revenue_prior",
                (vals["revenue"] - vals["revenue_prior"])
                / vals["revenue_prior"], ["revenue", "revenue_prior"])
        else:
            missing["revenue_growth"] = [n for n in
                                         ("revenue", "revenue_prior")
                                         if n not in vals]
        if "net_income" in vals and "net_income_prior" in vals \
                and vals["net_income_prior"]:
            put("earnings_growth",
                "(net_income - net_income_prior) / net_income_prior",
                (vals["net_income"] - vals["net_income_prior"])
                / vals["net_income_prior"],
                ["net_income", "net_income_prior"])
        else:
            missing["earnings_growth"] = [n for n in
                                          ("net_income",
                                           "net_income_prior")
                                          if n not in vals]

        # ---- EBITDA (informational) ----
        if "ebitda" not in vals and "ebit" in vals and "d_and_a" in vals:
            vals["ebitda"] = vals["ebit"] + vals["d_and_a"]
            metrics["ebitda"] = {
                "value": vals["ebitda"],
                "formula": "ebit + d_and_a",
                "inputs": {"ebit": vals["ebit"],
                           "d_and_a": vals["d_and_a"]},
            }

        return FundamentalReport(instrument_id, metrics, missing,
                                scale_to)
