"""Enumerations and small value objects for the acquisition layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class AssetClass(str, Enum):
    EQUITY = "equity"
    ETF = "etf"
    INDEX = "index"
    CRYPTO = "crypto"
    FX = "fx"
    COMMODITY = "commodity"
    FUTURE = "future"
    BOND = "bond"
    OTHER = "other"


class DataCategory(str, Enum):
    MARKET_DATA = "market_data"
    FUNDAMENTALS = "fundamentals"
    NEWS = "news"
    MACRO = "macro"
    CALENDAR = "calendar"
    FILINGS = "filings"
    SHARIAH = "shariah"


class ProviderStatus(str, Enum):
    """Honest lifecycle states — an adapter class alone is only
    IMPLEMENTED."""

    IMPLEMENTED = "IMPLEMENTED"
    CONFIGURED = "CONFIGURED"
    CONNECTED = "CONNECTED"
    OPERATIONAL = "OPERATIONAL"
    DEGRADED = "DEGRADED"
    UNAVAILABLE = "UNAVAILABLE"
    UNVERIFIED = "UNVERIFIED"


#: ordered "goodness" — lower is better for selection ranking
_STATUS_RANK: dict[ProviderStatus, int] = {
    ProviderStatus.OPERATIONAL: 0,
    ProviderStatus.CONNECTED: 1,
    ProviderStatus.DEGRADED: 2,
    ProviderStatus.CONFIGURED: 3,
    ProviderStatus.IMPLEMENTED: 4,
    ProviderStatus.UNVERIFIED: 5,
    ProviderStatus.UNAVAILABLE: 6,
}


def status_rank(status: ProviderStatus) -> int:
    return _STATUS_RANK[status]


class QualityStatus(str, Enum):
    VERIFIED = "VERIFIED"
    VALIDATED = "VALIDATED"
    PARTIALLY_VALIDATED = "PARTIALLY_VALIDATED"
    CONFLICTED = "CONFLICTED"
    STALE = "STALE"
    INCOMPLETE = "INCOMPLETE"
    INVALID = "INVALID"
    UNVERIFIED = "UNVERIFIED"


class DataLatency(str, Enum):
    """Never label delayed data as real-time."""

    REALTIME = "realtime"
    DELAYED = "delayed"
    EOD = "eod"
    UNKNOWN = "unknown"


class Interval(str, Enum):
    MINUTE_1 = "1m"
    MINUTE_5 = "5m"
    HOUR_1 = "1h"
    DAY_1 = "1d"
    WEEK_1 = "1w"
    MONTH_1 = "1mo"
    QUARTER_1 = "1q"
    YEAR_1 = "1y"


class Frequency(str, Enum):
    REALTIME = "realtime"
    INTRADAY = "intraday"
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    ANNUAL = "annual"
    EVENT = "event"


class JobStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class AuthRequirement(str, Enum):
    NONE = "none"
    ENV_KEY = "env_key"


@dataclass(frozen=True)
class RateLimitSpec:
    """Declared or configured request budget for a provider.

    ``requests``/``per_seconds`` implement a token bucket;
    ``daily_limit`` caps a rolling 24h window; ``concurrency`` caps
    simultaneous in-flight calls. ``documented`` distinguishes provider
    documentation from our conservative defaults.
    """

    requests: int = 5
    per_seconds: float = 1.0
    daily_limit: int = 500
    concurrency: int = 2
    documented: bool = False
    note: str = ""

    @classmethod
    def from_config(cls, data: dict[str, Any], default: "RateLimitSpec") -> "RateLimitSpec":
        return cls(
            requests=int(data.get("requests", default.requests)),
            per_seconds=float(data.get("per_seconds", default.per_seconds)),
            daily_limit=int(data.get("daily_limit", default.daily_limit)),
            concurrency=int(data.get("concurrency", default.concurrency)),
            documented=default.documented,
            note=str(data.get("note", default.note)),
        )


@dataclass(frozen=True)
class VerificationInfo:
    """What was actually verified, and what was not."""

    docs_url: str = ""
    docs_verified_on: str = ""
    live_verified: bool = False
    live_note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "docs_url": self.docs_url,
            "docs_verified_on": self.docs_verified_on,
            "live_verified": self.live_verified,
            "live_note": self.live_note,
        }


@dataclass(frozen=True)
class ProviderHealth:
    status: ProviderStatus = ProviderStatus.UNVERIFIED
    last_error: str = ""
    last_success_at: float | None = None
    last_attempt_at: float | None = None
    consecutive_failures: int = 0
    total_requests: int = 0
    total_failures: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "last_error": self.last_error,
            "last_success_at": self.last_success_at,
            "last_attempt_at": self.last_attempt_at,
            "consecutive_failures": self.consecutive_failures,
            "total_requests": self.total_requests,
            "total_failures": self.total_failures,
        }


@dataclass(frozen=True)
class ProviderAvailability:
    provider_id: str
    usable: bool
    status: ProviderStatus
    reasons: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "usable": self.usable,
            "status": self.status.value,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class SourceMeta:
    """Provenance facts attached to every acquisition result."""

    provider_id: str
    source_ref: str
    retrieved_at: str
    original_timestamp: str = ""
    latency_ms: float = 0.0
    data_latency: DataLatency = DataLatency.UNKNOWN
    attribution: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "source_ref": self.source_ref,
            "retrieved_at": self.retrieved_at,
            "original_timestamp": self.original_timestamp,
            "latency_ms": round(self.latency_ms, 3),
            "data_latency": self.data_latency.value,
            "attribution": self.attribution,
        }


@dataclass(frozen=True)
class RawRecord:
    """Provider output before normalization.

    ``payload`` is the raw item (kept verbatim when licensing permits);
    ``extracted`` holds lightly-plucked fields a provider can safely
    provide (timestamps, ids) to help the normalizer.
    """

    payload: dict[str, Any]
    extracted: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ProviderResult:
    records: tuple[RawRecord, ...]
    source: SourceMeta


__all__ = [
    "AssetClass",
    "DataCategory",
    "ProviderStatus",
    "status_rank",
    "QualityStatus",
    "DataLatency",
    "Interval",
    "Frequency",
    "JobStatus",
    "AuthRequirement",
    "RateLimitSpec",
    "VerificationInfo",
    "ProviderHealth",
    "ProviderAvailability",
    "SourceMeta",
    "RawRecord",
    "ProviderResult",
]
