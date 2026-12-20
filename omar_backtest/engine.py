"""Historical backtest engine — strict chronological simulation.

Processing order per timestamp (never future-informed):

1. corporate actions with ex_date ≤ ts (splits via adjusted price
   scale, dividends credited as cash)
2. pending order fills against this bar (decisions from earlier
   bars — ``next_bar_open`` fill model by default)
3. feature/signal evaluation on THIS bar's row (features are causal
   rolling computations ≤ ts)
4. risk checks + sizing (constraints clamped with reasons)
5. new simulated orders (fill on a later bar)
6. portfolio mark-to-market at this bar's close → equity curve

The audit trail records every stage: data → feature → signal →
risk → order → execution → portfolio → performance.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping, Sequence

from omar_quant.errors import QuantError, SnapshotError
from omar_quant.expressions import materialise, parse, ternary
from omar_quant.strategy import StrategySpec, validate_spec
from omar_quant.types import FeatureDef, SnapshotRef

from .manifest import build_input_manifest
from .execution import (ExecutionConfig, ExecutionEngine, OrderStatus,
                        SimOrder)
from .portfolio import Fill, Portfolio
from .risk import evaluate_all
from .sizing import size_position
from .store import BacktestStore

D = Decimal

SOFTWARE_VERSION = "phase3-1.0"


class BacktestError(QuantError):
    pass


@dataclass
class BacktestConfig:
    """Explicit simulation configuration (echoed in reports)."""
    instruments: tuple[str, ...] = ()
    interval: str = "1d"
    start: str = ""
    end: str = ""
    initial_cash: Decimal = D("100000")
    mode: str = "portfolio"          # single | portfolio
    snapshot_id: str = ""            # reuse a recorded snapshot
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    liquidate_at_end: bool = False
    risk_free: float = 0.0
    benchmark_id: str = ""
    random_seed: int = 0             # reserved (deterministic runs)
    max_bars: int = 5_000            # bounded historical range
    require_point_in_time: bool = False  # fail closed until availability is verifiable

    def to_dict(self) -> dict[str, Any]:
        return {
            "instruments": list(self.instruments),
            "interval": self.interval, "start": self.start,
            "end": self.end,
            "initial_cash": str(self.initial_cash),
            "mode": self.mode, "snapshot_id": self.snapshot_id,
            "execution": self.execution.to_dict(),
            "liquidate_at_end": self.liquidate_at_end,
            "risk_free": self.risk_free,
            "benchmark_id": self.benchmark_id,
            "random_seed": self.random_seed,
            "max_bars": self.max_bars,
            "require_point_in_time": self.require_point_in_time,
        }


@dataclass
class BacktestResult:
    run_id: str
    strategy_id: str
    strategy_version: str
    status: str                      # ok | unevaluable | failed
    config: dict[str, Any]
    snapshot: dict[str, Any]
    equity_curve: list[tuple[str, str]]
    trades: list[dict[str, Any]]
    orders: list[dict[str, Any]]
    metrics: dict[str, Any]
    warnings: list[str]
    audit: list[dict[str, Any]]
    final_portfolio: dict[str, Any]
    created_at: str
    software_version: str = SOFTWARE_VERSION
    unevaluable_decisions: int = 0
    signal_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "status": self.status, "config": self.config,
            "snapshot": self.snapshot,
            "equity_curve": [list(p) for p in self.equity_curve],
            "trades": self.trades, "orders": self.orders,
            "metrics": self.metrics, "warnings": self.warnings,
            "audit": self.audit,
            "final_portfolio": self.final_portfolio,
            "created_at": self.created_at,
            "software_version": self.software_version,
            "unevaluable_decisions": self.unevaluable_decisions,
            "signal_counts": self.signal_counts,
        }


class BacktestEngine:
    """Runs one strategy over one snapshot, strictly as-of."""

    def __init__(self, bars: Any, features: Any, snapshots: Any,
                 store: BacktestStore | None = None, *,
                 actions: Any = None,
                 calendar_fn: Any = None) -> None:
        self._bars = bars
        self._features = features
        self._snapshots = snapshots
        self._store = store
        self._actions = actions
        self._calendar = calendar_fn

    # ------------------------------------------------------------ run
    def run(self, strategy: StrategySpec,
            config: BacktestConfig) -> BacktestResult:
        # Fail before reading any data or creating a snapshot. Current bar
        # and action contracts cannot establish historical availability or
        # revision state; never silently downgrade a strict request.
        if config.require_point_in_time:
            raise BacktestError(
                "strict point-in-time simulation unavailable: historical "
                "bar and corporate-action availability/revisions are unverified",
                context={"category": "missing_historical_availability"})
        # ---- 0. validate everything up front --------------------
        report = validate_spec(strategy)
        if not report.ok:
            raise BacktestError(
                "strategy invalid: " + "; ".join(report.errors),
                context={"errors": list(report.errors)})
        if config.mode not in ("single", "portfolio"):
            raise BacktestError(f"unknown mode {config.mode!r}")
        instruments = tuple(config.instruments or strategy.universe)
        if not instruments:
            raise BacktestError("no instruments to simulate")
        if config.mode == "single" and len(instruments) != 1:
            raise BacktestError(
                "single mode needs exactly one instrument")
        if not config.start or not config.end or \
                config.start >= config.end:
            raise BacktestError("start must precede end")

        warnings: list[str] = list(report.warnings)
        if strategy.state != "validated" and \
                strategy.state != "active":
            warnings.append(
                f"strategy state is {strategy.state!r} — research "
                "run, not an active strategy")

        # ---- 1. snapshot (recorded, verified inputs) ------------
        ref = self._resolve_snapshot(instruments, config)

        warnings.append("Feature warm-up bars are outside the recorded snapshot; full input reproducibility is not verified.")

        # ---- 2. load decision-window bars + warm-up -------------
        defs = self._feature_defs(strategy, warnings)
        warmup_start = self._warmup_start(config.start, defs,
                                          config.interval)
        bars_by_inst: dict[str, list[Any]] = {}
        raw_bars_by_inst: dict[str, list[Any]] = {}
        for inst in ref.instruments:
            rows = self._fetch(inst, config.interval, warmup_start,
                               config.end)
            if not rows:
                continue
            raw_bars_by_inst[inst] = list(rows)
            rows = self._adjust(inst, rows, through=config.end)
            bars_by_inst[inst] = rows
        if not bars_by_inst:
            raise BacktestError(
                "no bars in decision window — refusing to simulate "
                "empty data")

        # ---- 3. feature rows (causal, warm-up aware) ------------
        rows_by_inst: dict[str, list[dict[str, Any]]] = {}
        for inst, rows in bars_by_inst.items():
            rows_by_inst[inst] = self._features.rows(
                inst, defs, interval=config.interval,
                start=warmup_start, end=config.end,
                limit=config.max_bars)

        action_inputs: dict[str, list[Any]] = {}
        action_error = ""
        if self._actions is None:
            action_error = "corporate action service unavailable"
        else:
            try:
                action_inputs = {inst: list(self._actions.list(inst))
                                 for inst in ref.instruments}
            except Exception as exc:
                action_error = type(exc).__name__
        manifest = build_input_manifest(
            bars=raw_bars_by_inst, feature_rows=rows_by_inst,
            actions=action_inputs, strategy=strategy.to_dict(),
            config=config.to_dict(), warmup_start=warmup_start,
            feature_definitions=[d.to_dict() for d in defs],
            feature_version=self._features.ENGINE_VERSION,
            software_version=SOFTWARE_VERSION, action_error=action_error)
        warnings.append("Input manifest is incomplete; full reproducibility and historical availability are not verified.")
        warnings.append("Corporate-action back-adjustment can use later information within the evaluation period; features and execution use different price scales. Temporal and accounting correctness are not verified.")

        # ---- 4. engine pieces -----------------------------------
        execution = ExecutionEngine(config.execution,
                                    calendar_fn=self._calendar)
        portfolio = Portfolio(initial_cash=config.initial_cash,
                              starting_ts=config.start)
        audit: list[dict[str, Any]] = []
        equity_curve: list[tuple[str, str]] = []
        warnings_out = list(warnings)
        applied_actions: set[tuple[str, str]] = set()
        last_prices: dict[str, Decimal] = {}
        pending: list[SimOrder] = []
        uneval = 0
        signals = {"buy": 0, "sell": 0, "hold": 0, "exit": 0,
                   "unevaluable": 0}

        # merged chronological events: (ts, inst, row, bar)
        events: list[tuple[str, str, dict[str, Any], Any]] = []
        for inst, rr in rows_by_inst.items():
            bar_by_ts = {b.ts: b for b in bars_by_inst[inst]}
            for r in rr:
                if config.start <= r["ts"] <= config.end:
                    b = bar_by_ts.get(r["ts"])
                    if b is not None:
                        events.append((r["ts"], inst, r, b))
        events.sort(key=lambda e: (e[0], e[1]))
        if len(events) > config.max_bars * max(1, len(instruments)):
            raise BacktestError(
                "timeline exceeds configured max_bars bound",
                context={"points": len(events)})
        if not events:
            raise BacktestError(
                "no observations inside the decision window")

        entry_ast = materialise(parse(strategy.entry_expr))
        exit_ast = materialise(parse(strategy.exit_expr))
        weights: dict[str, Decimal] = {}

        audit.append({"stage": "data", "ts": config.start,
                      "snapshot_id": ref.snapshot_id,
                      "content_hash": ref.content_hash[:16],
                      "instruments": list(ref.instruments),
                      "bar_count": ref.bar_count})
        audit.append({"stage": "feature", "ts": config.start,
                      "defs": [d.to_dict() for d in defs],
                      "warmup_start": warmup_start,
                      "engine": self._features.ENGINE_VERSION})

        for ts, inst, row, bar in events:
            # (1) corporate actions ≤ ts (once per action)
            self._apply_actions(portfolio, inst, ts,
                                applied_actions, audit)

            # (2) fill pending orders created on earlier bars
            still_pending: list[SimOrder] = []
            for o in pending:
                if o.instrument_id != inst:
                    still_pending.append(o)
                    continue
                fills = execution.process_bar(bar, [o])
                for f in fills:
                    portfolio.apply_fill(f)
                    weights = portfolio.weights(last_prices | {
                        inst: D(str(bar.close))})
                    audit.append({
                        "stage": "execution", "ts": ts,
                        "order_id": f.order_id,
                        "side": f.side,
                        "qty": str(f.quantity),
                        "price": str(f.price),
                        "fee": str(f.fee)})
                if o.status in (OrderStatus.PENDING,
                                OrderStatus.PARTIALLY_FILLED):
                    still_pending.append(o)
            pending = still_pending

            # mark price at this close (as-of ≤ ts)
            last_prices[inst] = D(str(bar.close))

            # (3) signals — only this bar's information
            exit_v = ternary(exit_ast, row)
            entry_v = ternary(entry_ast, row)
            has_pos = inst in portfolio.positions and \
                portfolio.positions[inst].quantity > 0
            action = "hold"
            if exit_v is True and has_pos:
                action = "exit"
            elif entry_v is True and not has_pos:
                action = "buy"
            elif exit_v is None or entry_v is None:
                uneval += 1
                action = "unevaluable"
            signals[action] = signals.get(action, 0) + 1

            # (4) risk + sizing → order
            if action == "exit" and has_pos:
                qty = portfolio.positions[inst].quantity
                order = execution.submit(
                    instrument_id=inst, side="sell", quantity=qty,
                    ts=ts, strategy_id=strategy.strategy_id)
                pending.append(order)
                audit.append({"stage": "signal", "ts": ts,
                              "instrument_id": inst,
                              "action": "exit",
                              "reason": "exit condition true"})
                audit.append({"stage": "risk", "ts": ts,
                              "order_id": order.order_id,
                              "check": "flatten position",
                              "result": "allowed"})
            elif action == "buy":
                equity = portfolio.equity(last_prices)
                vol = self._vol_at(row, defs)
                sizing = size_position(
                    strategy.sizing, equity=equity,
                    cash=portfolio.cash,
                    price=D(str(bar.close)),
                    params=dict(strategy.sizing_params),
                    vol=vol, weights=weights,
                    portfolio_constraints=strategy
                    .portfolio_constraints)
                audit.append({"stage": "risk", "ts": ts,
                              "instrument_id": inst,
                              "sizing": sizing.to_dict()})
                if sizing.reason:
                    warnings_out.append(
                        f"{ts} {inst}: {sizing.reason}")
                if sizing.quantity > 0:
                    order = execution.submit(
                        instrument_id=inst, side="buy",
                        quantity=sizing.quantity, ts=ts,
                        strategy_id=strategy.strategy_id)
                    pending.append(order)
                    audit.append({
                        "stage": "order", "ts": ts,
                        "order_id": order.order_id,
                        "instrument_id": inst,
                        "qty": str(sizing.quantity),
                        "constraint": sizing.binding_constraint})

            # same-bar-close fill model (explicit, warned)
            if config.execution.fill_model == "same_bar_close":
                still: list[SimOrder] = []
                for o in pending:
                    if o.instrument_id != inst:
                        still.append(o)
                        continue
                    fills = execution.process_bar(bar, [o])
                    for f in fills:
                        portfolio.apply_fill(f)
                        audit.append({
                            "stage": "execution", "ts": ts,
                            "order_id": f.order_id,
                            "side": f.side,
                            "qty": str(f.quantity),
                            "price": str(f.price),
                            "fee": str(f.fee),
                            "model": "same_bar_close"})
                    if o.status in (OrderStatus.PENDING,
                                    OrderStatus.PARTIALLY_FILLED):
                        still.append(o)
                pending = still

            # (5) equity mark at close
            eq = portfolio.equity(last_prices)
            equity_curve.append((ts, str(eq.quantize(
                D("0.01")))))

        # ---- 5. end-of-run --------------------------------------
        if config.liquidate_at_end and equity_curve:
            last_ts = equity_curve[-1][0]
            for inst, pos in list(portfolio.positions.items()):
                if pos.quantity <= 0:
                    continue
                px = last_prices.get(inst)
                if px is None:
                    continue
                fee = pos.quantity * px * \
                    config.execution.fee_bps / D("10000")
                from .portfolio import Fill as _Fill
                portfolio.apply_fill(_Fill(
                    ts=last_ts, instrument_id=inst, side="sell",
                    quantity=pos.quantity, price=px,
                    fee=fee.quantize(D("0.00000001")),
                    order_id="end-liquidation"))
                warnings_out.append(
                    f"end liquidation of {inst} at final close "
                    f"{px} (assumption: fills at last observed "
                    "close with fees)")
            equity_curve.append((last_ts, str(portfolio.cash
                                              .quantize(D("0.01")))))
        # expire anything still pending (honest end state)
        if equity_curve:
            execution.expire_day_orders(equity_curve[-1][0])
        for o in pending:
            if o.status in (OrderStatus.PENDING,
                            OrderStatus.PARTIALLY_FILLED):
                o.transition(OrderStatus.EXPIRED,
                             reason="backtest ended")
                o.closed_ts = equity_curve[-1][0] if equity_curve \
                    else config.end

        # ---- 6. metrics + audit closure -------------------------
        curve_vals = [float(v) for _, v in equity_curve]
        bench = None
        if config.benchmark_id in bars_by_inst:
            bench = [float(r["close"])
                     for r in rows_by_inst[config.benchmark_id]
                     if config.start <= r["ts"] <= config.end]
        metrics = evaluate_all(
            curve_vals, risk_free=config.risk_free,
            benchmark=bench if bench and len(bench) ==
            len(curve_vals) else None)
        reconciled = portfolio.reconcile(last_prices)
        final_prices = {k: str(v) for k, v in last_prices.items()}
        audit.append({"stage": "performance", "ts":
                      equity_curve[-1][0] if equity_curve else "",
                      "metrics": {k: v.get("value")
                                  for k, v in metrics.items()
                                  if isinstance(v, dict)},
                      "reconciliation": reconciled})
        status = "ok"
        if uneval > 0 and not portfolio.fills:
            status = "unevaluable"
        run_id = "bt-" + hashlib.sha256(
            f"{strategy.strategy_id}|{strategy.version}|"
            f"{ref.snapshot_id}|{uuid.uuid4()}".encode()
        ).hexdigest()[:16]
        result = BacktestResult(
            run_id=run_id, strategy_id=strategy.strategy_id,
            strategy_version=strategy.version, status=status,
            config=config.to_dict(), snapshot=ref.to_dict(),
            equity_curve=equity_curve,
            trades=[{
                "ts": f.ts, "instrument_id": f.instrument_id,
                "side": f.side, "qty": str(f.quantity),
                "price": str(f.price), "fee": str(f.fee),
                "order_id": f.order_id}
                for f in portfolio.fills],
            orders=execution.history(), metrics=metrics,
            warnings=list(dict.fromkeys(warnings_out)),
            audit=audit,
            final_portfolio=portfolio.snapshot(
                equity_curve[-1][0] if equity_curve else config.end,
                last_prices),
            created_at=datetime.now(timezone.utc).isoformat(
                timespec="seconds"),
            unevaluable_decisions=uneval,
            signal_counts=signals)
        result.snapshot["input_manifest"] = manifest
        result.final_portfolio["final_prices"] = final_prices
        self._persist(result, ref)
        return result

    # ------------------------------------------------------ helpers
    def _resolve_snapshot(self, instruments: Sequence[str],
                          config: BacktestConfig) -> SnapshotRef:
        if config.snapshot_id:
            ref = self._snapshots.get(config.snapshot_id)
            if ref is None:
                raise BacktestError(
                    f"snapshot {config.snapshot_id!r} not found")
            if (set(ref.instruments) != set(instruments) or
                    ref.interval != config.interval or ref.start != config.start or
                    ref.end != config.end):
                raise BacktestError("snapshot selection does not match backtest configuration")
            try:
                self._snapshots.load(ref, verify=True)
            except SnapshotError as exc:
                raise BacktestError(f"snapshot verification failed: {exc}") from exc
            return ref
        try:
            return self._snapshots.create(
                list(instruments), interval=config.interval,
                start=config.start, end=config.end)
        except SnapshotError as exc:
            raise BacktestError(f"snapshot failed: {exc}") from None

    @staticmethod
    def _feature_defs(strategy: StrategySpec,
                      warnings: list[str]) -> list[FeatureDef]:
        defs: list[FeatureDef] = []
        seen: set[str] = set()
        for src in (strategy.entry_expr, strategy.exit_expr):
            ast = parse(src)
            materialise(ast)
            try:
                more = FeatureService_defs(src)
            except Exception as exc:
                raise BacktestError("feature definition extraction failed") from exc
            for d in more:
                if d.name not in seen:
                    seen.add(d.name)
                    defs.append(d)
        return defs

    @staticmethod
    def _warmup_start(start: str, defs: Sequence[FeatureDef],
                      interval: str) -> str:
        window = 60
        for d in defs:
            w = int(d.params.get("window")
                    or d.params.get("period") or 0)
            window = max(window, w)
        try:
            base = datetime.fromisoformat(start)
            if base.tzinfo is None:
                base = base.replace(tzinfo=timezone.utc)
            delta = timedelta(days=int(window * 3) + 30)
            return (base - delta).isoformat(timespec="seconds")
        except ValueError:
            return start

    def _fetch(self, instrument_id: str, interval: str,
               start: str, end: str) -> list[Any]:
        out: list[Any] = []
        offset = 0
        while True:
            chunk = self._bars.get_range(
                instrument_id, interval=interval, start=start,
                end=end, limit=500, offset=offset,
                ascending=True)
            out.extend(chunk)
            if len(chunk) < 500:
                return out
            offset += 500
            if offset > 10_000:
                raise BacktestError(
                    "instrument history exceeds 10k bars bound")

    def _adjust(self, instrument_id: str, rows: list[Any], *,
                through: str
                ) -> list[Any]:
        if self._actions is None:
            return rows
        try:
            return list(self._actions.adjust_prices(
                rows, instrument_id=instrument_id, through=through))
        except Exception as exc:
            raise BacktestError("corporate-action adjustment failed") from exc

    @staticmethod
    def _vol_at(row: Mapping[str, Any],
                defs: Sequence[FeatureDef]) -> Decimal | None:
        for d in defs:
            if d.kind == "volatility":
                v = row.get(d.name)
                if v is not None:
                    return v
        return None

    def _apply_actions(self, portfolio: Portfolio, inst: str,
                       ts: str,
                       applied: set[tuple[str, str]],
                       audit: list[dict[str, Any]]) -> None:
        if self._actions is None:
            return
        try:
            actions = self._actions.list(inst)
        except Exception as exc:
            raise BacktestError("corporate-action lookup failed") from exc
        eligible: dict[tuple[str, str], Any] = {}
        for a in actions:
            ex = str(getattr(a, "ex_date", "") or "")
            at = getattr(a.action_type, "value", str(a.action_type))
            if not ex:
                raise BacktestError(
                    f"corporate action for {inst} has no effective time",
                    context={"instrument_id": inst, "action_type": at,
                             "category": "missing_effective_time"})
            if ex > ts:
                continue
            event_key = (ex, at)
            if event_key in eligible and eligible[event_key] != a:
                raise BacktestError(
                    f"ambiguous corporate actions for {inst} at {ex}: {at}",
                    context={"instrument_id": inst, "action_type": at,
                             "effective_time": ex, "category": "conflicting_actions"})
            eligible[event_key] = a
        for (ex, at), a in eligible.items():
            key = (inst, ex + ":" + str(a.action_type))
            if key in applied:
                continue
            if at == "dividend" and a.amount is not None:
                before = portfolio.cash
                portfolio.apply_dividend(
                    inst, D(str(a.amount)), ts)
                applied.add(key)
                audit.append({
                    "stage": "corporate_action", "ts": ts,
                    "instrument_id": inst,
                    "type": "dividend",
                    "amount": str(a.amount),
                    "cash_delta": str(portfolio.cash - before)})
            elif at in ("split", "reverse_split"):
                # Legacy adjusted-price accounting; not point-in-time safe.
                applied.add(key)
                audit.append({
                    "stage": "corporate_action", "ts": ts,
                    "instrument_id": inst,
                    "type": at,
                    "handling": "split back-adjusted price scale "
                                "(portfolio qty unchanged)"})
            else:
                raise BacktestError(
                    f"unsupported corporate action {at!r} for {inst} at {ex}",
                    context={"category": "unsupported_corporate_action",
                             "instrument_id": inst, "action_type": at,
                             "effective_time": ex})

    def _persist(self, result: BacktestResult,
                 ref: SnapshotRef) -> None:
        if self._store is None:
            return
        try:
            self._store.put_run({
                "namespace": "backtest",
                "run_id": result.run_id,
                "strategy_id": result.strategy_id,
                "strategy_version": result.strategy_version,
                "snapshot_id": ref.snapshot_id,
                "status": result.status,
                "created_at": result.created_at,
                "config_json": BacktestStore.dumps(result.config),
                "result_json": BacktestStore.dumps(result.to_dict()),
                "metrics_json": BacktestStore.dumps(result.metrics),
                "warnings_json": BacktestStore.dumps(
                    result.warnings),
                "version": 1,
            })
        except Exception:
            # persistence failure must surface to caller via health,
            # not silently drop the run — re-raise as BacktestError
            raise

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        if self._store is None:
            return None
        row = self._store.get_run(run_id)
        if row is None:
            return None
        return BacktestStore.loads(row.get("result_json", ""), {})


def FeatureService_defs(src: str) -> list[FeatureDef]:
    """Late-bound to avoid circular import at module load."""
    from omar_quant.features import FeatureService
    # FeatureService.defs_for_expression needs an instance only for
    # validation — the call mapping itself is stateless.
    return _defs_for_expression(src)


def _defs_for_expression(src: str) -> list[FeatureDef]:
    from omar_quant.expressions import calls_used, materialise, parse
    from omar_quant.features import FeatureService
    ast = parse(src)
    materialise(ast)
    out: list[FeatureDef] = []
    # reuse the class-level call mapping via a throwaway instance
    svc = FeatureService.__new__(FeatureService)
    for name, args in calls_used(ast):
        out.extend(svc._call_defs(name, args))
    return out
