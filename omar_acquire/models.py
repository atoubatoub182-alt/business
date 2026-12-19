"""Normalized financial data models.

Rules baked into these types:

* precise financial values are ``Decimal`` (never float);
* missing values are ``None`` — never silently zero;
* timestamps are timezone-aware (UTC unless the source zone is
  explicitly preserved in metadata);
* original currency/units are preserved alongside normalized values;
* adjusted vs unadjusted price data carries explicit metadata.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping

from .types import DataCategory, DataLatency, Frequency, QualityStatus


# ---------------------------------------------------------------- market ---

@dataclass(frozen=True)
class Quote:
    instrument_id: str
    price: Decimal
    currency: str
    ts: datetime                      # observation time (aware)
    provider_id: str
    latency: DataLatency = DataLatency.UNKNOWN
    bid: Decimal | None = None
    ask: Decimal | None = None
    open_: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    previous_close: Decimal | None = None
    volume: Decimal | None = None
    quality: QualityStatus = QualityStatus.UNVERIFIED
    source_ref: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "price": str(self.price),
            "currency": self.currency,
            "ts": self.ts.isoformat(),
            "provider_id": self.provider_id,
            "latency": self.latency.value,
            "bid": str(self.bid) if self.bid is not None else None,
            "ask": str(self.ask) if self.ask is not None else None,
            "open": str(self.open_) if self.open_ is not None else None,
            "high": str(self.high) if self.high is not None else None,
            "low": str(self.low) if self.low is not None else None,
            "previous_close": (
                str(self.previous_close)
                if self.previous_close is not None
                else None
            ),
            "volume": str(self.volume) if self.volume is not None else None,
            "quality": self.quality.value,
            "source_ref": self.source_ref,
        }


@dataclass(frozen=True)
class OHLCVBar:
    instrument_id: str
    interval: str                     # Interval.value
    ts: datetime                      # bar open time (aware, UTC)
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal | None = None
    currency: str = ""
    provider_id: str = ""
    #: True when the series is adjusted for splits/dividends
    adjusted: bool | None = None
    adjustment_note: str = ""
    quality: QualityStatus = QualityStatus.UNVERIFIED
    source_ref: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "interval": self.interval,
            "ts": self.ts.isoformat(),
            "open": str(self.open),
            "high": str(self.high),
            "low": str(self.low),
            "close": str(self.close),
            "volume": str(self.volume) if self.volume is not None else None,
            "currency": self.currency,
            "provider_id": self.provider_id,
            "adjusted": self.adjusted,
            "adjustment_note": self.adjustment_note,
            "quality": self.quality.value,
            "source_ref": self.source_ref,
        }


@dataclass(frozen=True)
class ClosePoint:
    """Close-only observation (FX reference rates, index levels…).

    Never padded into fake OHLCV: ``kind`` on the series records that
    high/low/open do not exist at the source.
    """

    ts: datetime
    close: Decimal


@dataclass(frozen=True)
class PriceSeries:
    instrument_id: str
    kind: str                         # "ohlcv" | "close_only"
    points: tuple[Any, ...]           # OHLCVBar | ClosePoint
    provider_id: str = ""
    currency: str = ""
    adjusted: bool | None = None
    adjustment_note: str = ""
    latency: DataLatency = DataLatency.UNKNOWN

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "kind": self.kind,
            "count": len(self.points),
            "provider_id": self.provider_id,
            "currency": self.currency,
            "adjusted": self.adjusted,
            "adjustment_note": self.adjustment_note,
            "latency": self.latency.value,
        }


@dataclass(frozen=True)
class MarketSession:
    exchange: str
    session_date: date
    open_time: datetime | None
    close_time: datetime | None
    status: str                       # open|closed|pre|post|unknown
    provider_id: str = ""


@dataclass(frozen=True)
class TradingCalendar:
    exchange: str
    dates: tuple[date, ...]
    provider_id: str = ""


@dataclass(frozen=True)
class CorporateAction:
    instrument_id: str
    action_type: str                  # dividend|split|merger|other
    ex_date: date
    record_date: date | None = None
    pay_date: date | None = None
    ratio: Decimal | None = None      # split ratio
    amount: Decimal | None = None     # cash dividend per share
    currency: str = ""
    provider_id: str = ""
    raw: Mapping[str, Any] = field(default_factory=dict)


# ----------------------------------------------------------- fundamentals ---

@dataclass(frozen=True)
class CompanyProfile:
    instrument_id: str
    name: str = ""
    cik: str = ""
    exchange: str = ""
    sector: str = ""
    industry: str = ""
    country: str = ""
    currency: str = ""
    description: str = ""
    website: str = ""
    provider_id: str = ""
    business_activities: tuple[str, ...] = ()
    revenue_segments: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FinancialStatement:
    """One reported period of one statement type.

    ``line_items`` maps canonical field name -> ``Decimal | None``;
    None means the source did not report the value (never zero).
    ``scale`` documents source units (e.g. "millions") explicitly —
    values are normalized to absolute units and the scale preserved.
    """

    instrument_id: str
    statement_type: str               # income|balance|cash_flow
    period_start: date | None
    period_end: date
    fiscal_period: str                # Q1..Q4 / FY
    currency: str
    scale: str = "units"
    line_items: Mapping[str, Decimal | None] = field(default_factory=dict)
    filed_at: datetime | None = None
    filing_id: str = ""
    provider_id: str = ""
    source_ref: str = ""
    original_values: Mapping[str, Any] = field(default_factory=dict)
    quality: QualityStatus = QualityStatus.UNVERIFIED


@dataclass(frozen=True)
class EarningsEvent:
    instrument_id: str
    period_end: date | None
    reported_at: datetime | None
    eps_actual: Decimal | None = None
    eps_estimate: Decimal | None = None
    revenue_actual: Decimal | None = None
    revenue_estimate: Decimal | None = None
    currency: str = ""
    provider_id: str = ""


# ------------------------------------------------------------------ news ---

@dataclass(frozen=True)
class NewsArticle:
    article_id: str
    headline: str
    url: str
    publisher: str
    published_at: datetime             # publication time (aware)
    retrieved_at: datetime             # ingestion time (aware)
    excerpt: str = ""
    language: str = ""
    topics: tuple[str, ...] = ()
    event_classes: tuple[str, ...] = ()
    related_instruments: tuple[str, ...] = ()
    source_reliability: str = ""
    provider_id: str = ""
    #: when the underlying EVENT happened, if different from publication
    event_occurred_at: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "article_id": self.article_id,
            "headline": self.headline,
            "url": self.url,
            "publisher": self.publisher,
            "published_at": self.published_at.isoformat(),
            "retrieved_at": self.retrieved_at.isoformat(),
            "excerpt": self.excerpt,
            "language": self.language,
            "topics": list(self.topics),
            "event_classes": list(self.event_classes),
            "related_instruments": list(self.related_instruments),
            "source_reliability": self.source_reliability,
            "provider_id": self.provider_id,
            "event_occurred_at": (
                self.event_occurred_at.isoformat()
                if self.event_occurred_at
                else None
            ),
        }


# ----------------------------------------------------------------- macro ---

@dataclass(frozen=True)
class EconomicSeriesMeta:
    series_id: str
    indicator: str                    # e.g. "inflation", "gdp", "policy_rate"
    title: str = ""
    units: str = ""
    frequency: Frequency = Frequency.MONTHLY
    seasonal_adjustment: str = ""     # "seasonally_adjusted"|"nsa"|""
    geography: str = ""
    source: str = ""
    provider_id: str = ""


@dataclass(frozen=True)
class EconomicObservation:
    series_id: str
    period: str                       # "2026-Q3", "2026-11", "2026"
    value: Decimal | None             # None = missing, never 0
    observation_date: date | None = None
    release_date: date | None = None
    revision_date: date | None = None
    units: str = ""
    frequency: Frequency = Frequency.MONTHLY
    seasonal_adjustment: str = ""
    geography: str = ""
    provider_id: str = ""
    source_ref: str = ""
    quality: QualityStatus = QualityStatus.UNVERIFIED


@dataclass(frozen=True)
class CalendarEvent:
    event_id: str
    title: str
    scheduled_at: datetime             # aware
    category: str                      # rate_decision|inflation|gdp|employment|…
    geography: str = ""
    importance: str = ""
    provider_id: str = ""
    source_ref: str = ""


# --------------------------------------------------------------- filings ---

@dataclass(frozen=True)
class Filing:
    cik: str
    form_type: str
    accession: str
    filed_at: datetime
    title: str = ""
    url: str = ""
    document_url: str = ""
    provider_id: str = ""


# --------------------------------------------------------------- shariah ---

@dataclass(frozen=True)
class ShariahInputs:
    """Screening INPUTS only — no methodology is applied here.

    Assembled from fundamentals/profile data for a future configurable
    screening engine (debt/cash ratios, business activities, revenue
    segments). Thresholds are intentionally NOT embedded.
    """

    instrument_id: str
    total_debt: Decimal | None = None
    cash_and_equivalents: Decimal | None = None
    total_assets: Decimal | None = None
    business_activities: tuple[str, ...] = ()
    revenue_segments: Mapping[str, Any] = field(default_factory=dict)
    interest_bearing_items: Mapping[str, Decimal | None] = field(
        default_factory=dict
    )
    provider_id: str = ""
    note: str = "inputs only; screening methodology not applied"


__all__ = [
    "Quote",
    "OHLCVBar",
    "ClosePoint",
    "PriceSeries",
    "MarketSession",
    "TradingCalendar",
    "CorporateAction",
    "CompanyProfile",
    "FinancialStatement",
    "EarningsEvent",
    "NewsArticle",
    "EconomicSeriesMeta",
    "EconomicObservation",
    "CalendarEvent",
    "Filing",
    "ShariahInputs",
    "DataCategory",
]
