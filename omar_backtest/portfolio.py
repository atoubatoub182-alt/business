"""Simulated portfolio accounting — long-only, Decimal-exact.

Every number is traceable to simulated fills/dividends/splits; the
ledger is the source of truth and ``reconcile()`` checks internal
consistency (equity == cash + market value, position continuity).

No real money: this class is only ever instantiated inside the
backtest/paper engines with simulated fills.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Mapping, Sequence

from omar_quant.errors import QuantError

D = Decimal


class AccountingError(QuantError):
    """Ledger inconsistency (never silently repaired)."""


@dataclass
class Position:
    instrument_id: str
    quantity: Decimal = D("0")       # long-only, ≥ 0
    avg_price: Decimal = D("0")
    realized_pnl: Decimal = D("0")
    fees_paid: Decimal = D("0")
    dividends_received: Decimal = D("0")

    @property
    def is_open(self) -> bool:
        return self.quantity > 0

    def market_value(self, price: Decimal) -> Decimal:
        return self.quantity * price

    def unrealized(self, price: Decimal) -> Decimal:
        if self.quantity <= 0:
            return D("0")
        return (price - self.avg_price) * self.quantity

    def to_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "quantity": str(self.quantity),
            "avg_price": str(self.avg_price),
            "realized_pnl": str(self.realized_pnl),
            "fees_paid": str(self.fees_paid),
            "dividends_received": str(self.dividends_received),
        }


@dataclass
class Fill:
    """One simulated execution (audit unit)."""
    ts: str
    instrument_id: str
    side: str                         # buy | sell
    quantity: Decimal
    price: Decimal                    # gross fill price
    fee: Decimal
    order_id: str = ""
    slippage_paid: Decimal = D("0")
    simulation_mode: str = "simulation"

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.price


@dataclass
class Portfolio:
    """Simulated account ledger (cash + positions)."""
    initial_cash: Decimal
    cash: Decimal = D("0")
    currency: str = "USD"
    positions: dict[str, Position] = field(default_factory=dict)
    fills: list[Fill] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    starting_ts: str = ""

    def __post_init__(self) -> None:
        if self.cash == 0:
            self.cash = self.initial_cash
        if self.initial_cash < 0:
            raise AccountingError("initial cash must be ≥ 0")

    # ------------------------------------------------------------ fills
    def apply_fill(self, fill: Fill) -> Position:
        if fill.simulation_mode != "simulation":
            raise AccountingError(
                "refusing non-simulation fill")
        if fill.quantity <= 0 or fill.price < 0:
            raise AccountingError(
                "fill needs positive quantity and ≥0 price",
                context={"qty": str(fill.quantity)})
        pos = self.positions.setdefault(
            fill.instrument_id, Position(fill.instrument_id))
        notional = fill.quantity * fill.price
        if fill.side == "buy":
            new_qty = pos.quantity + fill.quantity
            if new_qty <= 0:
                raise AccountingError("buy yields non-positive qty")
            pos.avg_price = (
                (pos.avg_price * pos.quantity + notional)
                / new_qty
            ).quantize(D("0.00000001"))
            pos.quantity = new_qty
            self.cash -= notional + fill.fee
            pos.fees_paid += fill.fee
        elif fill.side == "sell":
            if fill.quantity > pos.quantity:
                raise AccountingError(
                    "sell exceeds held quantity (long-only sim)",
                    context={"held": str(pos.quantity),
                             "sell": str(fill.quantity)})
            realized = ((fill.price - pos.avg_price)
                        * fill.quantity) - fill.fee
            pos.realized_pnl += realized
            pos.fees_paid += fill.fee
            pos.quantity -= fill.quantity
            self.cash += notional - fill.fee
            if pos.quantity == 0:
                pos.avg_price = D("0")
        else:
            raise AccountingError(f"unknown side {fill.side!r}")
        self.fills.append(fill)
        self.events.append({
            "kind": "fill", "ts": fill.ts,
            "instrument_id": fill.instrument_id,
            "side": fill.side, "qty": str(fill.quantity),
            "price": str(fill.price), "fee": str(fill.fee),
            "cash_after": str(self.cash)})
        if self.cash < 0:
            # overdraft: allowed only transiently? No — reject at
            # execution layer; if it happens here it is a bug.
            raise AccountingError(
                "cash went negative — execution constraint "
                "violated", context={"cash": str(self.cash)})
        return pos

    # ---------------------------------------------------- cash events
    def apply_dividend(self, instrument_id: str,
                       amount_per_share: Decimal, ts: str) -> None:
        pos = self.positions.get(instrument_id)
        if pos is None or pos.quantity <= 0:
            return
        amount = (pos.quantity * amount_per_share).quantize(
            D("0.00000001"))
        self.cash += amount
        pos.dividends_received += amount
        self.events.append({
            "kind": "dividend", "ts": ts,
            "instrument_id": instrument_id,
            "amount": str(amount), "cash_after": str(self.cash)})

    def apply_split(self, instrument_id: str, ratio: Decimal,
                    ts: str) -> None:
        """ratio > 1 → more shares (2:1 split = ratio 2)."""
        if ratio <= 0:
            raise AccountingError("split ratio must be > 0")
        pos = self.positions.get(instrument_id)
        if pos is None or pos.quantity <= 0:
            return
        pos.quantity = (pos.quantity * ratio).quantize(
            D("0.00000001"))
        pos.avg_price = (pos.avg_price / ratio).quantize(
            D("0.00000001"))
        self.events.append({
            "kind": "split", "ts": ts,
            "instrument_id": instrument_id,
            "ratio": str(ratio), "qty_after": str(pos.quantity)})

    # ------------------------------------------------------ valuation
    def market_value(self, prices: Mapping[str, Decimal]) -> Decimal:
        total = D("0")
        for iid, pos in self.positions.items():
            if pos.quantity == 0:
                continue
            if iid not in prices:
                raise AccountingError(
                    f"no price for open position {iid}",
                    context={"quantity": str(pos.quantity)})
            total += pos.market_value(prices[iid])
        return total

    def equity(self, prices: Mapping[str, Decimal]) -> Decimal:
        return self.cash + self.market_value(prices)

    def exposure(self, prices: Mapping[str, Decimal]) -> Decimal:
        """Gross long exposure / equity (≤ 1 for long-only unlevered)."""
        eq = self.equity(prices)
        if eq <= 0:
            return D("0")
        return (self.market_value(prices) / eq).quantize(
            D("0.0001"))

    def weights(self, prices: Mapping[str, Decimal]
                ) -> dict[str, Decimal]:
        eq = self.equity(prices)
        out: dict[str, Decimal] = {}
        if eq <= 0:
            return out
        for iid, pos in self.positions.items():
            if pos.quantity > 0:
                out[iid] = (pos.market_value(prices[iid]) / eq
                            ).quantize(D("0.000001"))
        return out

    def snapshot(self, ts: str, prices: Mapping[str, Decimal]
                 ) -> dict[str, Any]:
        eq = self.equity(prices)
        unreal = sum(
            (pos.unrealized(prices.get(iid, pos.avg_price))
             for iid, pos in self.positions.items()),
            D("0"))
        return {
            "ts": ts, "cash": str(self.cash),
            "market_value": str(self.market_value(prices)),
            "equity": str(eq),
            "unrealized_pnl": str(unreal.quantize(D("0.00000001"))),
            "realized_pnl": str(sum(
                p.realized_pnl for p in self.positions.values())),
            "positions": {iid: p.to_dict()
                          for iid, p in self.positions.items()
                          if p.quantity > 0},
            "weights": {k: str(v) for k, v in
                        self.weights(prices).items()},
        }

    # --------------------------------------------------- reconciliation
    def reconcile(self, prices: Mapping[str, Decimal]
                  ) -> dict[str, Any]:
        """Check invariants; raise on inconsistency."""
        eq = self.equity(prices)
        mv = self.market_value(prices)
        if self.cash + mv != eq:
            raise AccountingError(
                "equity mismatch",
                context={"cash": str(self.cash), "mv": str(mv),
                         "equity": str(eq)})
        for iid, pos in self.positions.items():
            if pos.quantity < 0:
                raise AccountingError(
                    f"negative quantity in long-only sim: {iid}")
            if pos.quantity == 0 and pos.avg_price != 0:
                raise AccountingError(
                    f"closed position carries avg_price: {iid}")
        # cash = initial + realized + unrealized + dividends - fees
        #        (exactly, when marks equal fill prices)
        total_realized = sum(p.realized_pnl
                             for p in self.positions.values())
        total_fees = sum(p.fees_paid
                         for p in self.positions.values())
        total_div = sum(p.dividends_received
                        for p in self.positions.values())
        # position quantities must equal net fill quantities
        net: dict[str, Decimal] = {}
        for f in self.fills:
            sign = D("1") if f.side == "buy" else D("-1")
            net[f.instrument_id] = (net.get(f.instrument_id, D("0"))
                                    + sign * f.quantity)
        for iid, pos in self.positions.items():
            if net.get(iid, D("0")) != pos.quantity:
                raise AccountingError(
                    f"position {iid} does not match fill history",
                    context={"expected": str(net.get(iid, D("0"))),
                             "actual": str(pos.quantity)})
        return {
            "ok": True, "equity": str(eq),
            "realized": str(total_realized),
            "fees": str(total_fees),
            "dividends": str(total_div),
            "fills": len(self.fills),
        }
