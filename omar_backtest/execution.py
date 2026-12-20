"""Simulated execution — orders, fills, slippage, fees, rejections.

Isolation guarantees:

* Every order carries ``simulation_mode="simulation"`` (enforced).
* No module in this package imports a broker/HTTP client; there is
  no code path from here to a live venue (asserted by security
  tests).
* Fill model default is **next-bar open** (decisions made on bar t
  fill at bar t+1) — never same-bar-close optimism unless the
  strategy explicitly declares it (and then warns).

Supported order types: market, limit, stop, stop_limit. Day orders
expire at the end of the processed session; partial fills are
volume-capped.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Sequence

from omar_quant.errors import QuantError
from omar_quant.types import SIMULATION_MODE, Side

from .portfolio import Fill

D = Decimal

MAX_ORDER_QTY = Decimal("1000000000")


class OrderStatus(str, Enum):
    PENDING = "pending"            # awaiting next bar
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


# explicit state machine — invalid transitions raise
TRANSITIONS: dict[OrderStatus, tuple[OrderStatus, ...]] = {
    OrderStatus.PENDING: (OrderStatus.PARTIALLY_FILLED,
                          OrderStatus.FILLED,
                          OrderStatus.REJECTED,
                          OrderStatus.CANCELLED,
                          OrderStatus.EXPIRED),
    OrderStatus.PARTIALLY_FILLED: (OrderStatus.PARTIALLY_FILLED,
                                   OrderStatus.FILLED,
                                   OrderStatus.REJECTED,
                                   OrderStatus.CANCELLED,
                                   OrderStatus.EXPIRED),
    OrderStatus.FILLED: (),
    OrderStatus.REJECTED: (),
    OrderStatus.CANCELLED: (),
    OrderStatus.EXPIRED: (),
}


class ExecutionError(QuantError):
    pass


@dataclass
class SimOrder:
    order_id: str
    instrument_id: str
    side: str                       # buy | sell
    quantity: Decimal
    order_type: str = "market"
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    tif: str = "day"
    status: OrderStatus = OrderStatus.PENDING
    filled_qty: Decimal = D("0")
    avg_fill_price: Decimal = D("0")
    fees: Decimal = D("0")
    created_ts: str = ""
    closed_ts: str = ""
    reject_reason: str = ""
    strategy_id: str = ""
    experiment_id: str = ""
    simulation_mode: str = SIMULATION_MODE
    fills: list[dict[str, Any]] = field(default_factory=list)

    @property
    def remaining(self) -> Decimal:
        return self.quantity - self.filled_qty

    def transition(self, target: OrderStatus,
                   *, reason: str = "") -> None:
        allowed = TRANSITIONS[self.status]
        if target not in allowed:
            raise ExecutionError(
                f"illegal order transition {self.status.value} → "
                f"{target.value}",
                context={"order_id": self.order_id})
        self.status = target
        if reason and target in (OrderStatus.REJECTED,
                                 OrderStatus.CANCELLED,
                                 OrderStatus.EXPIRED):
            self.reject_reason = reason

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "instrument_id": self.instrument_id,
            "side": self.side, "quantity": str(self.quantity),
            "order_type": self.order_type,
            "limit_price": str(self.limit_price)
            if self.limit_price is not None else None,
            "stop_price": str(self.stop_price)
            if self.stop_price is not None else None,
            "tif": self.tif, "status": self.status.value,
            "filled_qty": str(self.filled_qty),
            "avg_fill_price": str(self.avg_fill_price),
            "fees": str(self.fees),
            "created_ts": self.created_ts,
            "closed_ts": self.closed_ts,
            "reject_reason": self.reject_reason,
            "strategy_id": self.strategy_id,
            "experiment_id": self.experiment_id,
            "simulation_mode": self.simulation_mode,
            "fills": list(self.fills),
        }


@dataclass(frozen=True)
class ExecutionConfig:
    """Cost/liquidity assumptions (explicit, echoed in reports)."""
    fill_model: str = "next_bar_open"   # next_bar_open | same_bar_close
    slippage_bps: Decimal = D("5")
    fee_bps: Decimal = D("1")
    spread_bps: Decimal = D("2")
    volume_limit_pct: Decimal = D("0.10")  # max 10% of bar volume
    allow_partial: bool = True
    reject_on_session_close: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "fill_model": self.fill_model,
            "slippage_bps": str(self.slippage_bps),
            "fee_bps": str(self.fee_bps),
            "spread_bps": str(self.spread_bps),
            "volume_limit_pct": str(self.volume_limit_pct),
            "allow_partial": self.allow_partial,
            "reject_on_session_close": self.reject_on_session_close,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ExecutionConfig":
        def dec(key: str, default: str) -> Decimal:
            return Decimal(str(d.get(key, default)))
        return cls(
            fill_model=str(d.get("fill_model", "next_bar_open")),
            slippage_bps=dec("slippage_bps", "5"),
            fee_bps=dec("fee_bps", "1"),
            spread_bps=dec("spread_bps", "2"),
            volume_limit_pct=dec("volume_limit_pct", "0.10"),
            allow_partial=bool(d.get("allow_partial", True)),
            reject_on_session_close=bool(
                d.get("reject_on_session_close", True)),
        )


def order_id_for(instrument_id: str, side: str, ts: str,
                 seq: int, strategy_id: str = "") -> str:
    raw = f"{instrument_id}|{side}|{ts}|{seq}|{strategy_id}"
    return "ord-" + hashlib.sha256(raw.encode()).hexdigest()[:16]


class ExecutionEngine:
    """Pure simulation: applies orders against historical bars."""

    def __init__(self, config: ExecutionConfig | None = None, *,
                 calendar_fn: Any = None) -> None:
        self.config = config or ExecutionConfig()
        self._calendar = calendar_fn
        self.orders: dict[str, SimOrder] = []
        self._by_id: dict[str, SimOrder] = {}

    # ---------------------------------------------------------- submit
    def submit(self, *, instrument_id: str, side: str | Side,
               quantity: Decimal, ts: str,
               order_type: str = "market",
               limit_price: Decimal | None = None,
               stop_price: Decimal | None = None,
               tif: str = "day", strategy_id: str = "",
               experiment_id: str = "") -> SimOrder:
        side_v = side.value if isinstance(side, Side) else str(side)
        if side_v not in ("buy", "sell"):
            raise ExecutionError(f"bad side {side_v!r}")
        if order_type not in ("market", "limit", "stop",
                              "stop_limit"):
            raise ExecutionError(
                f"bad order type {order_type!r}")
        if quantity <= 0 or quantity > MAX_ORDER_QTY:
            raise ExecutionError(
                "quantity outside (0, max]",
                context={"qty": str(quantity)})
        if order_type in ("limit", "stop_limit") and \
                limit_price is None:
            raise ExecutionError(
                f"{order_type} order requires limit_price")
        if order_type in ("stop", "stop_limit") and \
                stop_price is None:
            raise ExecutionError(
                f"{order_type} order requires stop_price")
        oid = order_id_for(instrument_id, side_v, ts,
                           len(self.orders), strategy_id)
        order = SimOrder(
            order_id=oid, instrument_id=instrument_id,
            side=side_v, quantity=quantity, order_type=order_type,
            limit_price=limit_price, stop_price=stop_price, tif=tif,
            created_ts=ts, strategy_id=strategy_id,
            experiment_id=experiment_id)
        self.orders.append(order)
        self._by_id[oid] = order
        return order

    def get(self, order_id: str) -> SimOrder | None:
        return self._by_id.get(order_id)

    def cancel(self, order_id: str, *, ts: str,
               reason: str = "user cancel") -> SimOrder:
        order = self._by_id.get(order_id)
        if order is None:
            raise ExecutionError(f"unknown order {order_id!r}")
        order.transition(OrderStatus.CANCELLED, reason=reason)
        order.closed_ts = ts
        return order

    # ----------------------------------------------------------- fills
    def process_bar(self, bar: Any,
                    pending: Sequence[SimOrder] = (),
                    ) -> list[Fill]:
        """Attempt fills for pending orders against ``bar``.

        Returns fills applied (caller updates the portfolio in the
        same order). Orders transition explicitly; invalid
        transitions raise.
        """
        fills: list[Fill] = []
        if self._calendar is not None and \
                not self._calendar(str(getattr(bar, "ts", ""))):
            for o in pending:
                if o.status in (OrderStatus.FILLED,
                                OrderStatus.REJECTED,
                                OrderStatus.CANCELLED,
                                OrderStatus.EXPIRED):
                    continue
                o.transition(OrderStatus.EXPIRED,
                             reason="market closed")
                o.closed_ts = str(bar.ts)
            return fills
        ts = str(getattr(bar, "ts", ""))
        for o in pending:
            if o.status in (OrderStatus.FILLED,
                            OrderStatus.REJECTED,
                            OrderStatus.CANCELLED,
                            OrderStatus.EXPIRED):
                continue
            fills.extend(self._try_fill(o, bar))
            # day orders live through their next fill attempt:
            # created before this bar → the attempt happened now →
            # expire the remainder at this session's close
            if (o.tif == "day" and o.created_ts < ts
                    and o.status in (OrderStatus.PENDING,
                                     OrderStatus.PARTIALLY_FILLED)):
                o.transition(OrderStatus.EXPIRED,
                             reason="day order expired")
                o.closed_ts = ts
        return fills

    def expire_day_orders(self, ts: str) -> None:
        for o in self.orders:
            if o.tif == "day" and o.status in (
                    OrderStatus.PENDING,
                    OrderStatus.PARTIALLY_FILLED):
                o.transition(OrderStatus.EXPIRED,
                             reason="day order expired")
                o.closed_ts = ts

    # -------------------------------------------------------- internals
    def _try_fill(self, o: SimOrder, bar: Any) -> list[Fill]:
        cfg = self.config
        open_ = D(str(bar.open))
        high = D(str(bar.high))
        low = D(str(bar.low))
        close = D(str(bar.close))
        volume = D(str(getattr(bar, "volume", 0) or 0))
        ts = str(bar.ts)

        # stop trigger
        if o.order_type in ("stop", "stop_limit"):
            assert o.stop_price is not None
            triggered = (o.side == "buy" and high >= o.stop_price) \
                or (o.side == "sell" and low <= o.stop_price)
            if not triggered:
                return []
            if o.order_type == "stop":
                # stop → market at stop/open (conservative: worse)
                ref = o.stop_price
                if o.side == "buy":
                    fill_ref = max(open_, ref)
                else:
                    fill_ref = min(open_, ref)
                return self._execute(o, bar, fill_ref, volume)
            # stop_limit: fall through to limit logic once triggered
            o.order_type = "limit"  # explicit state change

        if o.order_type == "limit":
            assert o.limit_price is not None
            lp = o.limit_price
            if o.side == "buy":
                # marketable when open ≤ limit: fill at min(open, lp)
                # = open (better price), else wait for low ≤ limit
                if open_ <= lp:
                    ref = open_
                elif low <= lp:
                    ref = lp
                else:
                    return []
            else:
                if open_ >= lp:
                    ref = open_
                elif high >= lp:
                    ref = lp
                else:
                    return []
            return self._execute(o, bar, ref, volume)

        # market
        return self._execute(o, bar, open_, volume)

    def _execute(self, o: SimOrder, bar: Any, ref: Decimal,
                 volume: Decimal) -> list[Fill]:
        cfg = self.config
        ts = str(bar.ts)
        # adverse slippage + half spread
        slip = ref * cfg.slippage_bps / D("10000")
        half_spread = ref * cfg.spread_bps / D("10000") / D("2")
        if o.side == "buy":
            price = ref + slip + half_spread
        else:
            price = ref - slip - half_spread
        if price < 0:
            price = D("0")

        # volume cap (liquidity limitation)
        max_qty = (volume * cfg.volume_limit_pct
                   if volume > 0 else o.remaining)
        fill_qty = min(o.remaining, max_qty)
        if fill_qty <= 0:
            if cfg.allow_partial:
                o.transition(OrderStatus.EXPIRED,
                             reason="no tradable volume")
                o.closed_ts = ts
                return []
            o.transition(OrderStatus.REJECTED,
                         reason="no tradable volume")
            o.closed_ts = ts
            return []
        if fill_qty < o.remaining and not cfg.allow_partial:
            o.transition(OrderStatus.REJECTED,
                         reason="volume limit (partial disabled)")
            o.closed_ts = ts
            return []

        fee = (fill_qty * price * cfg.fee_bps / D("10000")
               ).quantize(D("0.00000001"))
        fill = Fill(ts=ts, instrument_id=o.instrument_id,
                    side=o.side, quantity=fill_qty, price=price,
                    fee=fee, order_id=o.order_id,
                    slippage_paid=(slip * fill_qty).quantize(
                        D("0.00000001")))
        # avg price update
        new_qty = o.filled_qty + fill_qty
        o.avg_fill_price = (
            (o.avg_fill_price * o.filled_qty
             + price * fill_qty) / new_qty
        ).quantize(D("0.00000001"))
        o.filled_qty = new_qty
        o.fees += fee
        o.fills.append({
            "ts": ts, "qty": str(fill_qty),
            "price": str(price), "fee": str(fee)})
        if o.filled_qty >= o.quantity:
            o.transition(OrderStatus.FILLED)
            o.closed_ts = ts
        else:
            o.transition(OrderStatus.PARTIALLY_FILLED)
        return [fill]

    def history(self) -> list[dict[str, Any]]:
        return [o.to_dict() for o in self.orders]
