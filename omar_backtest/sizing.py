"""Position sizing — simulation-only, bounded, explicit.

Every model returns a :class:`SizingResult` carrying the target
quantity, the assumptions used, and — when the target is
infeasible — the *reason* (cash, exposure cap, position cap).
Constraints are never silently overridden: the result is clamped to
the binding constraint and the clamp is reported.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping

from omar_quant.errors import QuantError

D = Decimal


class SizingError(QuantError):
    pass


@dataclass
class SizingResult:
    quantity: Decimal
    feasible: bool
    target_value: Decimal = D("0")
    binding_constraint: str = ""
    reason: str = ""
    assumptions: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "quantity": str(self.quantity),
            "feasible": self.feasible,
            "target_value": str(self.target_value),
            "binding_constraint": self.binding_constraint,
            "reason": self.reason,
            "assumptions": dict(self.assumptions),
        }


def _floor_qty(value: Decimal, price: Decimal) -> Decimal:
    if price <= 0:
        return D("0")
    return (value / price).quantize(D("0.00000001"))


def size_position(
    model: str,
    *,
    equity: Decimal,
    cash: Decimal,
    price: Decimal,
    params: Mapping[str, Any],
    vol: Decimal | None = None,
    weights: Mapping[str, Decimal] | None = None,
    portfolio_constraints: Mapping[str, Any] | None = None,
) -> SizingResult:
    """Compute a target quantity for a BUY.

    ``vol`` = annualised volatility (for volatility_target /
    risk_budget), ``weights`` = current weights (equal_weight).
    """
    if price <= 0:
        raise SizingError("price must be > 0 for sizing")
    if equity < 0 or cash < 0:
        raise SizingError("equity/cash must be ≥ 0")
    cons = dict(portfolio_constraints or {})
    assumptions: dict[str, str] = {"model": model,
                                   "price": str(price),
                                   "equity": str(equity)}

    max_pos = Decimal(str(cons.get("max_position_pct", "1.0")))
    max_positions = int(cons.get("max_positions", 10_000))
    open_count = len([w for w in (weights or {}).values()
                      if w > 0])

    # base target value by model
    if model == "fixed_quantity":
        qty = Decimal(str(params.get("quantity", "0")))
        if qty <= 0:
            raise SizingError("fixed_quantity needs quantity > 0")
        target = qty * price
        assumptions["quantity"] = str(qty)
    elif model == "fixed_allocation":
        pct = Decimal(str(params.get("allocation_pct", "0.25")))
        if pct <= 0:
            raise SizingError("allocation_pct must be > 0")
        target = equity * pct
        assumptions["allocation_pct"] = str(pct)
    elif model == "equal_weight":
        if not weights:
            n = Decimal(max(1, int(params.get("universe_size",
                                              "1"))))
        else:
            n = Decimal(max(1, open_count + 1))
        pct = (Decimal("1") / n).quantize(D("0.000001"))
        target = equity * pct
        assumptions["equal_weight_pct"] = str(pct)
    elif model == "volatility_target":
        target_vol = Decimal(str(params.get("target_vol", "0.15")))
        if target_vol <= 0:
            raise SizingError("target_vol must be > 0")
        if vol is None or vol <= 0:
            return SizingResult(
                quantity=D("0"), feasible=False,
                binding_constraint="volatility",
                reason="volatility unavailable — sizing UNEVALUABLE "
                       "(no fabrication)",
                assumptions=assumptions)
        notional = equity * (target_vol / vol)
        target = notional
        assumptions["target_vol"] = str(target_vol)
        assumptions["vol_used"] = str(vol)
    elif model == "risk_budget":
        risk_pct = Decimal(str(params.get("risk_per_trade",
                                          "0.01")))
        stop_pct = Decimal(str(params.get("stop_pct", "0.05")))
        if stop_pct <= 0:
            raise SizingError("stop_pct must be > 0")
        if risk_pct <= 0:
            raise SizingError("risk_per_trade must be > 0")
        target = equity * risk_pct / stop_pct
        assumptions["risk_per_trade"] = str(risk_pct)
        assumptions["stop_pct"] = str(stop_pct)
    else:
        raise SizingError(f"unknown sizing model {model!r}",
                          context={"allowed": [
                              "fixed_quantity", "fixed_allocation",
                              "equal_weight", "volatility_target",
                              "risk_budget"]})

    # ---- constraints (clamped, reported — never silent) ----
    binding = ""
    reason = ""
    cap = equity * max_pos
    if target > cap:
        target = cap
        binding = "max_position_pct"
        reason = (f"target capped to {max_pos} of equity "
                  f"({max_position_label(max_pos)})")
    if open_count >= max_positions:
        return SizingResult(
            quantity=D("0"), feasible=False,
            target_value=target,
            binding_constraint="max_positions",
            reason=(f"max_positions={max_positions} reached "
                    f"({open_count} open)"),
            assumptions=assumptions)
    if target > cash:
        target = cash
        binding = binding or "cash"
        reason = (reason + "; " if reason else "") + \
            "capped to available cash"
    qty = _floor_qty(target, price)
    if qty <= 0:
        return SizingResult(
            quantity=D("0"), feasible=False,
            target_value=target,
            binding_constraint=binding or "rounding",
            reason=reason or "target rounds to zero quantity",
            assumptions=assumptions)
    return SizingResult(
        quantity=qty, feasible=True, target_value=qty * price,
        binding_constraint=binding, reason=reason,
        assumptions=assumptions)


def max_position_label(max_pos: Decimal) -> str:
    return f"{(max_pos * 100).quantize(D('0.01'))}%"
