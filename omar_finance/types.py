"""Canonical finance value objects: asset classes, statuses,
resolution outcomes, money helpers (Decimal-first)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


class AssetClass(str, Enum):
    """The nine asset classes this platform must understand.

    Deliberately *finance-canonical* — ``omar_acquire.AssetClass`` is
    the transport-level subset; :func:`to_acquire` / :func:`from_acquire`
    convert without touching Phase 1.
    """

    EQUITY = "equity"
    ETF = "etf"
    CRYPTO = "crypto"
    FX = "fx"
    COMMODITY = "commodity"
    INDEX = "index"
    BOND = "bond"
    FUND = "fund"
    MACRO = "macro"

    @classmethod
    def coerce(cls, value: "AssetClass | str") -> "AssetClass":
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError as exc:
            from .errors import InstrumentValidationError
            raise InstrumentValidationError(
                f"unknown asset class {value!r}",
                context={"asset_class": str(value)[:32]},
            ) from exc


#: finance → acquire (transport) mapping. fund/macro have no acquire
#: transport class yet; they travel as ``other`` with explicit query
#: parameters — documented, not silently dropped.
_ACQUIRE_MAP: dict[AssetClass, str] = {
    AssetClass.EQUITY: "equity",
    AssetClass.ETF: "etf",
    AssetClass.CRYPTO: "crypto",
    AssetClass.FX: "fx",
    AssetClass.COMMODITY: "commodity",
    AssetClass.INDEX: "index",
    AssetClass.BOND: "bond",
    AssetClass.FUND: "other",
    AssetClass.MACRO: "other",
}
_ACQUIRE_REVERSE: dict[str, AssetClass] = {
    "equity": AssetClass.EQUITY,
    "etf": AssetClass.ETF,
    "crypto": AssetClass.CRYPTO,
    "fx": AssetClass.FX,
    "commodity": AssetClass.COMMODITY,
    "index": AssetClass.INDEX,
    "bond": AssetClass.BOND,
    "future": AssetClass.COMMODITY,
}
# 'other' has no single finance answer — callers pass an explicit hint.


def to_acquire(asset_class: AssetClass | str) -> str:
    """Transport-level asset class for ``omar_acquire`` requests."""
    return _ACQUIRE_MAP[AssetClass.coerce(asset_class)]


def from_acquire(value: str, *, default: AssetClass | None = None
                 ) -> AssetClass | None:
    """Reverse map an acquire asset class. ``other`` has no single
    finance answer — returns ``default`` (or None) instead of guessing."""
    key = str(value).strip().lower()
    if key == "other":
        return default
    return _ACQUIRE_REVERSE.get(key, default)


class InstrumentStatus(str, Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    DELISTED = "delisted"
    INACTIVE = "inactive"
    MERGED = "merged"
    UNKNOWN = "unknown"


#: statuses that still count as "live" for screening/quotes
LIVE_STATUSES: frozenset[InstrumentStatus] = frozenset({
    InstrumentStatus.ACTIVE, InstrumentStatus.SUSPENDED,
    InstrumentStatus.UNKNOWN,
})


class ResolutionStatus(str, Enum):
    EXACT = "exact"            # unique confident match
    AMBIGUOUS = "ambiguous"    # >1 candidate — caller must disambiguate
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"      # stored mapping disagrees (data problem)


class MatchedBy(str, Enum):
    INSTRUMENT_ID = "instrument_id"
    PROVIDER_SYMBOL = "provider_symbol"
    SYMBOL_EXCHANGE = "symbol_exchange"
    SYMBOL = "symbol"
    ALIAS = "alias"
    NAME = "name"


@dataclass(frozen=True)
class ResolutionResult:
    """Outcome of symbol→instrument resolution (never a bare None)."""

    status: ResolutionStatus
    matched_by: MatchedBy | None = None
    instrument_id: str = ""
    candidates: tuple[str, ...] = ()
    reason: str = ""

    @property
    def unique(self) -> bool:
        return self.status is ResolutionStatus.EXACT

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "matched_by": self.matched_by.value if self.matched_by else None,
            "instrument_id": self.instrument_id,
            "candidates": list(self.candidates),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ExchangeInfo:
    """Market/venue metadata used by calendars and resolution."""

    code: str
    name: str = ""
    country: str = ""
    timezone: str = "UTC"
    currency: str = "USD"
    weekend: tuple[int, ...] = (5, 6)      # Mon=0 … Sun=6

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code, "name": self.name,
            "country": self.country, "timezone": self.timezone,
            "currency": self.currency, "weekend": list(self.weekend),
        }


@dataclass(frozen=True)
class SymbolChange:
    """Historical symbol rename / transfer record."""

    instrument_id: str
    old_symbol: str
    new_symbol: str
    effective_from: str = ""
    reason: str = ""
    source_ref: str = ""
    created_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "old_symbol": self.old_symbol, "new_symbol": self.new_symbol,
            "effective_from": self.effective_from, "reason": self.reason,
            "source_ref": self.source_ref, "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ProviderCapability:
    """Finance-level view of one provider's declared abilities."""

    provider_id: str
    name: str
    asset_classes: tuple[str, ...]
    data_categories: tuple[str, ...]
    intervals: tuple[str, ...]
    historical: bool
    realtime: bool
    update_frequency: str
    auth: str
    rate_limit: Mapping[str, Any] = field(default_factory=dict)
    limitations: tuple[str, ...] = ()
    verification: str = "UNVERIFIED"
    status: str = "IMPLEMENTED"

    def serves(self, *, category: str | None = None,
               asset_class: str | None = None) -> bool:
        if category is not None and category not in self.data_categories:
            return False
        if asset_class is not None and asset_class not in self.asset_classes:
            return False
        return True

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id, "name": self.name,
            "asset_classes": list(self.asset_classes),
            "data_categories": list(self.data_categories),
            "intervals": list(self.intervals),
            "historical": self.historical, "realtime": self.realtime,
            "update_frequency": self.update_frequency, "auth": self.auth,
            "rate_limit": dict(self.rate_limit),
            "limitations": list(self.limitations),
            "verification": self.verification, "status": self.status,
        }
