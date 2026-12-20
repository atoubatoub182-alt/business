"""Typed contracts for the quantitative foundation.

Everything here is data — no behaviour that could execute orders or
touch a network. ``SIMULATION_MODE`` is the explicit identity every
downstream simulation object must carry.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping

# Hard identity: Phase 3 objects are simulation-only by construction.
SIMULATION_MODE = "simulation"

INTERVALS = ("1m", "5m", "15m", "1h", "4h", "1d", "1w")
ASSET_CLASSES = ("equity", "etf", "crypto", "fx", "commodity",
                 "index", "bond", "fund", "macro")


class Lifecycle(str, Enum):
    """Strategy lifecycle — transitions validated by the registry."""
    DRAFT = "draft"
    VALIDATED = "validated"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    RETIRED = "retired"


ALLOWED_TRANSITIONS: dict[Lifecycle, tuple[Lifecycle, ...]] = {
    Lifecycle.DRAFT: (Lifecycle.VALIDATED,),
    Lifecycle.VALIDATED: (Lifecycle.ACTIVE, Lifecycle.DRAFT),
    Lifecycle.ACTIVE: (Lifecycle.SUSPENDED, Lifecycle.RETIRED),
    Lifecycle.SUSPENDED: (Lifecycle.ACTIVE, Lifecycle.RETIRED),
    Lifecycle.RETIRED: (),
}


class Action(str, Enum):
    BUY = "buy"
    SELL = "sell"
    EXIT = "exit"          # flatten the position
    HOLD = "hold"


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class ParamDef:
    """Strategy parameter with explicit type and bounds."""
    name: str
    type: str = "decimal"          # decimal | int | bool | str
    default: Any = None
    min: Decimal | int | None = None
    max: Decimal | int | None = None
    choices: tuple[Any, ...] = ()
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "type": self.type,
            "default": _jsonable(self.default),
            "min": _jsonable(self.min), "max": _jsonable(self.max),
            "choices": [_jsonable(c) for c in self.choices],
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "ParamDef":
        def num(v: Any) -> Any:
            if v is None or isinstance(v, bool):
                return v
            return Decimal(str(v)) if not isinstance(v, int) else v
        return cls(
            name=str(d["name"]), type=str(d.get("type", "decimal")),
            default=d.get("default"), min=num(d.get("min")),
            max=num(d.get("max")),
            choices=tuple(d.get("choices", ())),
            description=str(d.get("description", "")),
        )


@dataclass(frozen=True)
class SnapshotRef:
    """Pointer to a persisted dataset snapshot (reproducibility)."""
    snapshot_id: str
    created_at: str
    instruments: tuple[str, ...]
    interval: str
    start: str
    end: str
    content_hash: str
    providers: tuple[str, ...] = ()
    currencies: tuple[str, ...] = ()
    bar_count: int = 0
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "created_at": self.created_at,
            "instruments": list(self.instruments),
            "interval": self.interval,
            "start": self.start, "end": self.end,
            "content_hash": self.content_hash,
            "providers": list(self.providers),
            "currencies": list(self.currencies),
            "bar_count": self.bar_count,
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "SnapshotRef":
        return cls(
            snapshot_id=str(d["snapshot_id"]),
            created_at=str(d.get("created_at", "")),
            instruments=tuple(d.get("instruments", ())),
            interval=str(d.get("interval", "")),
            start=str(d.get("start", "")), end=str(d.get("end", "")),
            content_hash=str(d.get("content_hash", "")),
            providers=tuple(d.get("providers", ())),
            currencies=tuple(d.get("currencies", ())),
            bar_count=int(d.get("bar_count", 0)),
            warnings=tuple(d.get("warnings", ())),
        )


@dataclass(frozen=True)
class FeatureDef:
    """Versioned feature definition — parameters explicit."""
    name: str                      # output field name (e.g. sma_20)
    kind: str                      # sma|ema|rsi|macd_hist|atr|bb_pos|
                                   # volatility|return|volume_sma|range_pos
    params: Mapping[str, Any] = field(default_factory=dict)

    @property
    def fingerprint(self) -> str:
        raw = json.dumps({"name": self.name, "kind": self.kind,
                          "params": _jsonable(self.params)},
                         sort_keys=True)
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind,
                "params": _jsonable(self.params)}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "FeatureDef":
        return cls(name=str(d["name"]), kind=str(d["kind"]),
                   params=dict(d.get("params", {})))


@dataclass(frozen=True)
class FeatureValue:
    """One feature observation — warm-up and missing are visible."""
    instrument_id: str
    feature: str
    ts: str
    value: Decimal | None
    warmup: bool = False
    missing_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "feature": self.feature, "ts": self.ts,
            "value": str(self.value) if self.value is not None else None,
            "warmup": self.warmup,
            "missing_reason": self.missing_reason,
        }


@dataclass(frozen=True)
class Signal:
    """Strategy decision at simulated time (never future-dated)."""
    strategy_id: str
    instrument_id: str
    ts: str
    action: Action
    reason: str
    strength: Decimal = Decimal("0")
    params_used: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "instrument_id": self.instrument_id, "ts": self.ts,
            "action": self.action.value, "reason": self.reason,
            "strength": str(self.strength),
            "params_used": _jsonable(self.params_used),
        }


@dataclass(frozen=True)
class OrderIntent:
    """Simulation-only order intent.

    ``simulation_mode`` must equal :data:`SIMULATION_MODE`; the paper
    execution engine rejects anything else. There is no code path in
    this repository that converts an intent into a live order.
    """
    instrument_id: str
    side: Side
    quantity: Decimal
    order_type: str = "market"      # market|limit|stop|stop_limit
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    tif: str = "day"                # day|gtc
    strategy_id: str = ""
    experiment_id: str = ""
    reason: str = ""
    simulation_mode: str = SIMULATION_MODE
    created_ts: str = ""

    def __post_init__(self) -> None:
        if self.simulation_mode != SIMULATION_MODE:
            raise ValueError(
                "OrderIntent must be simulation-mode; live orders are "
                "out of scope for Phase 3")


def _jsonable(v: Any) -> Any:
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, Mapping):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, Enum):
        return v.value
    return v
