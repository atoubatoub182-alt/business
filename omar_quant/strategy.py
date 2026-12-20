"""Declarative strategy engine — versioned specs, validation,
lifecycle, templates.

A strategy is DATA, not executable code: entry/exit are restricted
expressions (see ``expressions.py``), sizing/constraints are typed
fields. The registry persists specs and enforces lifecycle
transitions (DRAFT → VALIDATED → ACTIVE ⇄ SUSPENDED → RETIRED).
Templates are *research* starting points, never profitability
claims.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Sequence

from omar_quant.errors import (BoundsError, ExpressionError,
                               StrategyStateError,
                               StrategyValidationError)
from omar_quant.expressions import fields_used, materialise, parse
from omar_quant.store import QuantStore, loads
from omar_quant.types import (ALLOWED_TRANSITIONS, INTERVALS,
                              Lifecycle, ParamDef)

MAX_UNIVERSE = 100
MAX_PARAMS = 40

VALID_SIZING = frozenset({
    "fixed_quantity", "fixed_allocation", "equal_weight",
    "volatility_target", "risk_budget",
})

TEMPLATES: dict[str, str] = {
    "trend_following": "research template — dual moving-average trend",
    "mean_reversion": "research template — band reversion",
    "momentum": "research template — trailing return ranking",
    "breakout": "research template — range breakout",
    "volatility": "research template — volatility regime filter",
    "relative_strength": "research template — vs benchmark slope",
    "multi_asset_allocation": "research template — equal-weight rebalance",
    "event_driven": "research template — event flag on/off",
}


@dataclass(frozen=True)
class ValidationReport:
    errors: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "errors": list(self.errors),
                "warnings": list(self.warnings)}


@dataclass(frozen=True)
class StrategySpec:
    """Declarative strategy definition (pure data)."""
    strategy_id: str
    name: str
    version: str
    description: str = ""
    universe: tuple[str, ...] = ()
    asset_classes: tuple[str, ...] = ()
    timeframe: str = "1d"
    required_inputs: tuple[str, ...] = ()
    entry_expr: str = ""
    exit_expr: str = ""
    sizing: str = "fixed_allocation"
    sizing_params: Mapping[str, Any] = field(default_factory=dict)
    portfolio_constraints: Mapping[str, Any] = field(default_factory=dict)
    risk_constraints: Mapping[str, Any] = field(default_factory=dict)
    execution_assumptions: Mapping[str, Any] = field(default_factory=dict)
    params: tuple[ParamDef, ...] = ()
    template: str = ""
    state: str = Lifecycle.DRAFT.value
    created_at: str = ""
    updated_at: str = ""
    research_note: str = ""

    # -------------------------------------------------------- derived
    @property
    def pk(self) -> str:
        return QuantStore.strategy_pk(self.strategy_id, self.version)

    @property
    def spec_hash(self) -> str:
        raw = json.dumps(self.to_dict(exclude_meta=True), sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def defaults(self) -> dict[str, Any]:
        return {p.name: p.default for p in self.params}

    def to_dict(self, *, exclude_meta: bool = False) -> dict[str, Any]:
        d: dict[str, Any] = {
            "strategy_id": self.strategy_id, "name": self.name,
            "version": self.version, "description": self.description,
            "universe": list(self.universe),
            "asset_classes": list(self.asset_classes),
            "timeframe": self.timeframe,
            "required_inputs": list(self.required_inputs),
            "entry_expr": self.entry_expr,
            "exit_expr": self.exit_expr,
            "sizing": self.sizing,
            "sizing_params": dict(self.sizing_params),
            "portfolio_constraints": dict(self.portfolio_constraints),
            "risk_constraints": dict(self.risk_constraints),
            "execution_assumptions": dict(self.execution_assumptions),
            "params": [p.to_dict() for p in self.params],
            "template": self.template,
            "research_note": self.research_note,
        }
        if not exclude_meta:
            d.update({"state": self.state,
                      "created_at": self.created_at,
                      "updated_at": self.updated_at})
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "StrategySpec":
        return cls(
            strategy_id=str(d["strategy_id"]), name=str(d["name"]),
            version=str(d["version"]),
            description=str(d.get("description", "")),
            universe=tuple(d.get("universe", ())),
            asset_classes=tuple(d.get("asset_classes", ())),
            timeframe=str(d.get("timeframe", "1d")),
            required_inputs=tuple(d.get("required_inputs", ())),
            entry_expr=str(d.get("entry_expr", "")),
            exit_expr=str(d.get("exit_expr", "")),
            sizing=str(d.get("sizing", "fixed_allocation")),
            sizing_params=dict(d.get("sizing_params", {})),
            portfolio_constraints=dict(
                d.get("portfolio_constraints", {})),
            risk_constraints=dict(d.get("risk_constraints", {})),
            execution_assumptions=dict(
                d.get("execution_assumptions", {})),
            params=tuple(ParamDef.from_dict(p)
                         for p in d.get("params", ())),
            template=str(d.get("template", "")),
            state=str(d.get("state", Lifecycle.DRAFT.value)),
            created_at=str(d.get("created_at", "")),
            updated_at=str(d.get("updated_at", "")),
            research_note=str(d.get("research_note", "")),
        )


# ----------------------------------------------------------- validation
def validate_spec(spec: StrategySpec,
                  *, features: Any = None) -> ValidationReport:
    """Full validation. Errors block VALIDATED; warnings inform."""
    errors: list[str] = []
    warnings: list[str] = []

    if not spec.strategy_id or len(spec.strategy_id) > 120:
        errors.append("strategy_id required (≤120 chars)")
    if not spec.name:
        errors.append("name required")
    if not spec.version or len(spec.version) > 40:
        errors.append("version required (≤40 chars)")
    if spec.timeframe not in INTERVALS:
        errors.append(f"timeframe {spec.timeframe!r} not in "
                      f"{list(INTERVALS)}")
    if not spec.universe:
        errors.append("universe must contain ≥1 instrument")
    if len(spec.universe) > MAX_UNIVERSE:
        errors.append(f"universe exceeds {MAX_UNIVERSE} instruments")
    if len(spec.params) > MAX_PARAMS:
        errors.append(f"params exceed {MAX_PARAMS}")
    if spec.sizing not in VALID_SIZING:
        errors.append(f"unknown sizing model {spec.sizing!r}; "
                      f"allowed {sorted(VALID_SIZING)}")
    if spec.template and spec.template not in TEMPLATES:
        errors.append(f"unknown template {spec.template!r}")

    # expressions
    req_inputs: set[str] = set()
    for label, src in (("entry", spec.entry_expr),
                       ("exit", spec.exit_expr)):
        if not src:
            errors.append(f"{label}_expr required")
            continue
        try:
            ast = parse(src)
            materialised = materialise(ast)
            req_inputs.update(fields_used(materialised))
        except (ExpressionError, BoundsError) as exc:
            errors.append(f"{label}_expr invalid: {exc}")
    # entry must be boolean-valued — heuristic: comparisons/boolean
    # operators present
    if spec.entry_expr and not _looks_boolean(spec.entry_expr):
        errors.append("entry_expr must be a boolean condition "
                      "(comparison or and/or/not)")
    if spec.exit_expr and not _looks_boolean(spec.exit_expr):
        errors.append("exit_expr must be a boolean condition")

    # required inputs must cover expression fields (feature fields
    # starting with f_ are provided by the feature engine)
    for f in sorted(req_inputs):
        if f.startswith("f_"):
            continue
        if f not in spec.required_inputs:
            errors.append(
                f"required_inputs missing market field {f!r}")

    # params
    seen: set[str] = set()
    for p in spec.params:
        if p.name in seen:
            errors.append(f"duplicate param {p.name!r}")
        seen.add(p.name)
        if p.type not in ("decimal", "int", "bool", "str"):
            errors.append(f"param {p.name}: unknown type {p.type!r}")
        if (p.min is not None and p.max is not None
                and p.type in ("decimal", "int")):
            lo, hi = Decimal(str(p.min)), Decimal(str(p.max))
            if lo > hi:
                errors.append(f"param {p.name}: min > max")
            if p.default is not None:
                d = Decimal(str(p.default))
                if d < lo or d > hi:
                    errors.append(
                        f"param {p.name}: default {d} outside "
                        f"[{lo}, {hi}]")
        if p.type == "str" and p.choices and p.default not in p.choices:
            errors.append(
                f"param {p.name}: default not in choices")

    # constraints sanity
    pc = spec.portfolio_constraints
    for key in ("max_position_pct", "max_gross_exposure",
                "max_sector_pct"):
        if key in pc:
            try:
                v = Decimal(str(pc[key]))
                if v <= 0:
                    errors.append(f"{key} must be > 0")
                elif key == "max_position_pct" and v > 1:
                    errors.append(f"{key} must be ≤ 1")
            except Exception:
                errors.append(f"{key} must be numeric")
    if "max_positions" in pc:
        try:
            if int(pc["max_positions"]) < 1:
                errors.append("max_positions must be ≥ 1")
        except (TypeError, ValueError):
            errors.append("max_positions must be an integer")

    ea = spec.execution_assumptions
    for key in ("slippage_bps", "fee_bps"):
        if key in ea:
            try:
                v = Decimal(str(ea[key]))
                if v < 0 or v > 1_000:
                    errors.append(f"{key} outside [0, 1000]")
            except Exception:
                errors.append(f"{key} must be numeric")
    fill = ea.get("fill_model", "next_bar_open")
    if fill not in ("next_bar_open", "same_bar_close"):
        errors.append(f"unknown fill_model {fill!r}")
    if fill == "same_bar_close":
        warnings.append(
            "same_bar_close fill model risks optimistic bias — "
            "prefer next_bar_open for research")

    if not spec.asset_classes:
        warnings.append("asset_classes empty — no asset-class "
                        "constraint declared")

    return ValidationReport(errors=tuple(errors),
                            warnings=tuple(warnings))


def _looks_boolean(src: str) -> bool:
    low = src.lower()
    return any(op in src for op in (">", "<", "==", "!=")) or \
        any(k in low.split() for k in ("and", "or", "not")) or \
        low.strip() in ("true", "false")


# ------------------------------------------------------------ registry
class StrategyRegistry:
    """Persisted, versioned strategy registry with lifecycle."""

    def __init__(self, store: QuantStore, *,
                 features: Any = None) -> None:
        self._store = store
        self._features = features

    def create(self, spec: StrategySpec, *,
               validate: bool = True) -> tuple[StrategySpec,
                                               ValidationReport]:
        if spec.state != Lifecycle.DRAFT.value:
            raise StrategyStateError(
                "new strategies must start in draft")
        if self._store.get_strategy(spec.strategy_id,
                                    spec.version) is not None:
            raise StrategyValidationError(
                f"strategy {spec.strategy_id}@{spec.version} "
                "already exists")
        report = validate_spec(spec, features=self._features) \
            if validate else ValidationReport()
        now = _now()
        saved = replace(spec, created_at=now, updated_at=now,
                        state=Lifecycle.DRAFT.value)
        self._store.put_strategy({
            "namespace": "quant",
            "strategy_pk": saved.pk,
            "strategy_id": saved.strategy_id,
            "version": saved.version,
            "name": saved.name,
            "state": saved.state,
            "spec_json": json.dumps(
                saved.to_dict(exclude_meta=True), sort_keys=True),
            "validation_json": json.dumps(report.to_dict()),
            "created_at": now, "updated_at": now,
            "version_col": 1,
        })
        return saved, report

    def validate(self, strategy_id: str, version: str
                 ) -> ValidationReport:
        spec = self.get(strategy_id, version)
        if spec is None:
            raise StrategyValidationError(
                f"strategy {strategy_id}@{version} not found")
        report = validate_spec(spec, features=self._features)
        self._store.update_strategy(strategy_id, version, {
            "validation_json": json.dumps(report.to_dict())})
        return report

    def transition(self, strategy_id: str, version: str,
                   target: Lifecycle | str
                   ) -> StrategySpec:
        target = Lifecycle.coerce(target) if not isinstance(
            target, Lifecycle) else target
        spec = self.get(strategy_id, version)
        if spec is None:
            raise StrategyValidationError(
                f"strategy {strategy_id}@{version} not found")
        current = Lifecycle(spec.state)
        allowed = ALLOWED_TRANSITIONS[current]
        if target not in allowed:
            raise StrategyStateError(
                f"illegal transition {current.value} → "
                f"{target.value}",
                context={"allowed": [t.value for t in allowed]})
        if target is Lifecycle.VALIDATED:
            report = validate_spec(spec,
                                   features=self._features)
            if not report.ok:
                raise StrategyValidationError(
                    "cannot validate: " + "; ".join(report.errors),
                    context={"errors": list(report.errors)})
        if target is Lifecycle.ACTIVE:
            if current not in (Lifecycle.VALIDATED,
                               Lifecycle.SUSPENDED):
                raise StrategyStateError(
                    "only validated/suspended strategies activate")
        now = _now()
        self._store.update_strategy(strategy_id, version, {
            "state": target.value, "updated_at": now})
        return replace(spec, state=target.value, updated_at=now)

    def get(self, strategy_id: str,
            version: str | None = None) -> StrategySpec | None:
        row = self._store.get_strategy(strategy_id, version)
        if row is None:
            return None
        spec = StrategySpec.from_dict(
            loads(row.get("spec_json", "{}"), {}))
        return replace(spec, state=str(row.get("state",
                                               spec.state)),
                       created_at=str(row.get("created_at", "")),
                       updated_at=str(row.get("updated_at", "")))

    def list(self, *, state: str | None = None
             ) -> list[StrategySpec]:
        rows = self._store.list_strategies(state=state)
        out = []
        for row in rows:
            spec = StrategySpec.from_dict(
                loads(row.get("spec_json", "{}"), {}))
            out.append(replace(
                spec, state=str(row.get("state", spec.state)),
                created_at=str(row.get("created_at", "")),
                updated_at=str(row.get("updated_at", ""))))
        return out

    def validation_of(self, strategy_id: str, version: str
                      ) -> dict[str, Any]:
        row = self._store.get_strategy(strategy_id, version)
        if row is None:
            raise StrategyValidationError(
                f"strategy {strategy_id}@{version} not found")
        return loads(row.get("validation_json", "{}"), {})


# ------------------------------------------------------------ templates
def make_template(template: str, *, strategy_id: str, version: str,
                  universe: Sequence[str],
                  params: Mapping[str, Any] | None = None
                  ) -> StrategySpec:
    """Build a research template spec (validated by caller).

    Templates express *research categories* — they are starting
    points for historical testing, not claims of profitability.
    """
    if template not in TEMPLATES:
        raise StrategyValidationError(
            f"unknown template {template!r}",
            context={"allowed": sorted(TEMPLATES)})
    p = dict(params or {})
    uni = tuple(dict.fromkeys(universe))
    if template == "trend_following":
        fast, slow = int(p.get("fast", 20)), int(p.get("slow", 100))
        entry = f"sma(close, {fast}) > sma(close, {slow})"
        exit_ = f"sma(close, {fast}) < sma(close, {slow})"
        sizing = "fixed_allocation"
        sp = {"allocation_pct": str(p.get("allocation_pct", "0.25"))}
    elif template == "mean_reversion":
        w = int(p.get("window", 20))
        k = p.get("k", "2")
        entry = (f"close < sma(close, {w}) - {k} * "
                 f"(rolling_volatility(close, {w}) * 0.01)")
        exit_ = f"close > sma(close, {w})"
        sizing = "fixed_allocation"
        sp = {"allocation_pct": str(p.get("allocation_pct", "0.25"))}
    elif template == "momentum":
        w = int(p.get("lookback", 90))
        entry = f"return(close, {w}) > {p.get('threshold', '0.05')}"
        exit_ = f"return(close, {w}) < {p.get('exit_threshold', '0')}"
        sizing = "equal_weight"
        sp = {}
    elif template == "breakout":
        w = int(p.get("window", 55))
        # breakout: close at the top of the N-day range
        entry = f"range_pos(close, {w}) > {p.get('threshold', '0.9')}"
        exit_ = f"range_pos(close, {w}) < {p.get('exit', '0.5')}"
        sizing = "fixed_allocation"
        sp = {"allocation_pct": str(p.get("allocation_pct", "0.25"))}
    elif template == "volatility":
        w = int(p.get("window", 20))
        entry = f"volatility(close, {w}) < {p.get('cap', '0.25')}"
        exit_ = f"volatility(close, {w}) > {p.get('floor', '0.5')}"
        sizing = "volatility_target"
        sp = {"target_vol": str(p.get("target_vol", "0.15"))}
    elif template == "relative_strength":
        w = int(p.get("window", 60))
        entry = (f"return(close, {w}) > "
                 f"{p.get('threshold', '0.0')}")
        exit_ = f"return(close, {w}) < {p.get('exit', '0.0')}"
        sizing = "equal_weight"
        sp = {}
    elif template == "multi_asset_allocation":
        w = int(p.get("rebalance_window", 21))
        entry = f"return(close, {w}) > {p.get('threshold', '0.0')}"
        exit_ = f"return(close, {w}) < {p.get('exit', '0.0')}"
        sizing = "equal_weight"
        sp = {"max_weight": str(p.get("max_weight", "0.34"))}
    else:  # event_driven — flag semantics expressed via momentum
        entry = f"return(close, {int(p.get('window', 5))}) > 0"
        exit_ = f"return(close, {int(p.get('window', 5))}) <= 0"
        sizing = "fixed_allocation"
        sp = {"allocation_pct": str(p.get("allocation_pct", "0.20"))}

    req: list[str] = ["open", "high", "low", "close", "volume"]
    spec = StrategySpec(
        strategy_id=strategy_id, name=f"{template} template",
        version=str(version),
        description=TEMPLATES[template],
        universe=uni,
        timeframe=str(p.get("timeframe", "1d")),
        required_inputs=tuple(req),
        entry_expr=entry, exit_expr=exit_,
        sizing=sizing, sizing_params=sp,
        portfolio_constraints={
            "max_position_pct": str(
                p.get("max_position_pct", "1.0")),
            "max_positions": int(p.get("max_positions",
                                       max(1, len(uni)))),
        },
        execution_assumptions={
            "fill_model": "next_bar_open",
            "slippage_bps": str(p.get("slippage_bps", "5")),
            "fee_bps": str(p.get("fee_bps", "1")),
        },
        params=tuple(ParamDef.from_dict(x) for x in p.get(
            "param_defs", ())),
        template=template,
        research_note=(f"Research template {template!r}: a "
                       "starting hypothesis for historical "
                       "testing — NOT a profitability claim."),
    )
    return spec


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
