"""Market-data value objects: bars, quotes, availability, quality,
corporate actions."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping


class AvailabilityStatus(str, Enum):
    """Explicit data availability — never fabricate a number."""

    AVAILABLE = "available"        # fresh, complete, no conflicts
    STALE = "stale"                # exists but older than threshold
    PARTIAL = "partial"            # gaps in requested/expected window
    MISSING = "missing"            # window requested, no observations
    CONFLICTING = "conflicting"    # unresolved provider disagreements
    UNVERIFIED = "unverified"      # present but source never verified
    UNAVAILABLE = "unavailable"    # no series at all / instrument unknown


class ObservationFlag(str, Enum):
    VALIDATED = "validated"
    OHLC_ADJUSTED = "ohlc_adjusted"        # high/low widened to fit o/c
    VOLUME_ASSUMED_ZERO = "volume_assumed_zero"
    TIMESTAMP_FLOORED = "timestamp_floored"
    CURRENCY_ASSUMED = "currency_assumed"
    SUSPICIOUS = "suspicious"
    LATE_ARRIVAL = "late_arrival"
    CORRECTED = "corrected"
    DUPLICATE_DROPPED = "duplicate_dropped"
    CROSS_SOURCE = "cross_source"


class ActionType(str, Enum):
    SPLIT = "split"
    REVERSE_SPLIT = "reverse_split"
    DIVIDEND = "dividend"
    SPINOFF = "spinoff"
    MERGER = "merger"
    DELISTING = "delisting"
    RIGHTS = "rights"
    OTHER = "other"


@dataclass(frozen=True)
class Bar:
    """One normalized OHLCV bar (UTC instant, decimal-quantized)."""

    instrument_id: str
    interval: str
    ts: str                       # ISO-8601 UTC
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    currency: str = ""
    provider_id: str = ""
    source_ref: str = ""
    fetched_at: str = ""
    flags: tuple[str, ...] = ()

    @property
    def bar_id(self) -> str:
        from .normalize import bar_id
        return bar_id(self.instrument_id, self.interval, self.ts)

    @property
    def typical_price(self) -> float:
        return (self.high + self.low + self.close) / 3.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "bar_id": self.bar_id,
            "instrument_id": self.instrument_id,
            "interval": self.interval, "ts": self.ts,
            "open": self.open, "high": self.high,
            "low": self.low, "close": self.close,
            "volume": self.volume, "currency": self.currency,
            "provider_id": self.provider_id,
            "source_ref": self.source_ref,
            "fetched_at": self.fetched_at,
            "flags": list(self.flags),
        }


@dataclass(frozen=True)
class Quote:
    """Latest available quote (bid/ask only when the provider sends
    them — absence is explicit, never faked)."""

    instrument_id: str
    last: float | None = None
    bid: float | None = None
    ask: float | None = None
    size_bid: float | None = None
    size_ask: float | None = None
    volume: float | None = None
    currency: str = ""
    ts: str = ""
    provider_id: str = ""
    source_ref: str = ""

    @property
    def spread(self) -> float | None:
        if self.bid is None or self.ask is None:
            return None
        return self.ask - self.bid

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "last": self.last, "bid": self.bid, "ask": self.ask,
            "size_bid": self.size_bid, "size_ask": self.size_ask,
            "volume": self.volume, "currency": self.currency,
            "ts": self.ts, "provider_id": self.provider_id,
            "source_ref": self.source_ref, "spread": self.spread,
        }


@dataclass(frozen=True)
class CorporateAction:
    instrument_id: str
    action_type: ActionType
    ex_date: str
    ratio: float | None = None          # split: new/old shares
    amount: float | None = None         # dividend per share
    currency: str = ""
    description: str = ""
    provider_id: str = ""
    source_ref: str = ""
    created_at: str = ""
    action_id: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "instrument_id": self.instrument_id,
            "action_type": self.action_type.value,
            "ex_date": self.ex_date, "ratio": self.ratio,
            "amount": self.amount, "currency": self.currency,
            "description": self.description,
            "provider_id": self.provider_id,
            "source_ref": self.source_ref,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class CorporateActionRevision:
    """One immutable, source-specific corporate-action observation.

    published_at and available_at are supplied by the source and must not
    be inferred from effective_at. recorded_at is local ingestion time.
    """
    revision_id: str
    event_id: str
    instrument_id: str
    provider_id: str
    source_ref: str
    revision_number: int
    action_type: ActionType
    effective_at: str
    published_at: str
    available_at: str
    recorded_at: str
    ratio: float | None = None
    amount: float | None = None
    currency: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"revision_id": self.revision_id, "event_id": self.event_id,
                "instrument_id": self.instrument_id, "provider_id": self.provider_id,
                "source_ref": self.source_ref, "revision_number": self.revision_number,
                "action_type": self.action_type.value, "effective_at": self.effective_at,
                "published_at": self.published_at, "available_at": self.available_at,
                "recorded_at": self.recorded_at, "ratio": self.ratio,
                "amount": self.amount, "currency": self.currency}


@dataclass(frozen=True)
class IngestReport:
    """Honest accounting of one ingest batch."""

    instrument_id: str
    interval: str
    received: int = 0
    inserted: int = 0
    duplicates_identical: int = 0
    conflicts: int = 0
    invalid: tuple[str, ...] = ()
    raw_saved: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "interval": self.interval, "received": self.received,
            "inserted": self.inserted,
            "duplicates_identical": self.duplicates_identical,
            "conflicts": self.conflicts,
            "invalid": list(self.invalid),
            "raw_saved": self.raw_saved,
        }


@dataclass(frozen=True)
class QualityReport:
    """Measurable quality dimensions for one series window.

    Scores are 0..1; ``notes`` explains every non-1.0 score. Passing
    basic validation is NOT called 'accurate' — see notes."""

    instrument_id: str
    interval: str
    window_start: str
    window_end: str
    completeness: float = 0.0
    freshness: float = 0.0
    consistency: float = 1.0
    continuity: float = 1.0
    cross_source_agreement: float | None = None
    expected_bars: int = 0
    actual_bars: int = 0
    ohlc_violations: int = 0
    gaps: tuple[str, ...] = ()
    conflicts: int = 0
    notes: tuple[str, ...] = ()
    computed_at: str = ""

    @property
    def overall(self) -> float:
        parts = [self.completeness, self.freshness, self.consistency,
                 self.continuity]
        if self.cross_source_agreement is not None:
            parts.append(self.cross_source_agreement)
        return round(sum(parts) / len(parts), 4) if parts else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "interval": self.interval,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "scores": {
                "completeness": self.completeness,
                "freshness": self.freshness,
                "consistency": self.consistency,
                "continuity": self.continuity,
                "cross_source_agreement": self.cross_source_agreement,
                "overall": self.overall,
            },
            "expected_bars": self.expected_bars,
            "actual_bars": self.actual_bars,
            "ohlc_violations": self.ohlc_violations,
            "gaps": list(self.gaps), "conflicts": self.conflicts,
            "notes": list(self.notes),
            "computed_at": self.computed_at,
        }


@dataclass(frozen=True)
class AvailabilityReport:
    instrument_id: str
    interval: str
    status: AvailabilityStatus
    detail: str = ""
    last_ts: str = ""
    bar_count: int = 0
    age_seconds: float | None = None
    open_conflicts: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "interval": self.interval,
            "status": self.status.value,
            "detail": self.detail, "last_ts": self.last_ts,
            "bar_count": self.bar_count,
            "age_seconds": self.age_seconds,
            "open_conflicts": self.open_conflicts,
        }
