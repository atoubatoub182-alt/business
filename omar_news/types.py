"""News intelligence types — items, entities, clusters, events."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any


class EventClass(str, Enum):
    """Confirmed-vs-rumor discipline for news events."""
    CONFIRMED = "confirmed"        # official filing/announcement
    RUMOR = "rumor"                # hedged sourcing ("sources say")
    SPECULATIVE = "speculative"    # analyst/opinion, no source claim
    UNVERIFIED = "unverified"      # neither confirmed nor hedged


class EventCategory(str, Enum):
    EARNINGS = "earnings"
    MA = "ma"                      # mergers & acquisitions
    LISTING = "listing"            # IPO / delisting / exchange
    DIVIDEND = "dividend"
    GUIDANCE = "guidance"
    REGULATORY = "regulatory"
    SECURITY = "security"          # hacks, breaches, incidents
    PARTNERSHIP = "partnership"
    MACRO = "macro"                # economic releases/policy
    MANAGEMENT = "management"      # CEO/board changes
    PRODUCT = "product"
    OTHER = "other"


class EntityKind(str, Enum):
    COMPANY = "company"
    TICKER = "ticker"
    PERSON = "person"
    INDEX = "index"
    SECTOR = "sector"
    CURRENCY = "currency"
    COUNTRY = "country"
    TOPIC = "topic"


@dataclass(frozen=True)
class Entity:
    kind: EntityKind
    text: str
    instrument_id: str = ""        # finance linkage when known
    confidence: float = 1.0

    def key(self) -> str:
        return f"{self.kind.value}:{self.text.lower()}"


@dataclass
class NewsItem:
    item_id: str
    headline: str
    url: str = ""
    url_norm: str = ""
    publisher: str = ""
    source_id: str = ""
    provider_id: str = ""
    published_at: str = ""
    fetched_at: str = ""
    excerpt: str = ""
    language: str = ""
    topics: tuple[str, ...] = ()
    related_instruments: tuple[str, ...] = ()
    sentiment_score: float | None = None
    sentiment_label: str = ""
    event_category: str = ""
    event_class: str = EventClass.UNVERIFIED.value
    event_confidence: float = 0.0
    cluster_id: str = ""
    archived: bool = False
    raw_json: str = "{}"

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["topics"] = list(self.topics)
        d["related_instruments"] = list(self.related_instruments)
        return d


@dataclass
class Cluster:
    cluster_id: str
    headline: str
    event_class: str = EventClass.UNVERIFIED.value
    event_category: str = ""
    item_count: int = 0
    first_seen: str = ""
    last_seen: str = ""
    instrument_ids: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    status: str = "active"         # active | archived

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["instrument_ids"] = list(self.instrument_ids)
        d["sources"] = list(self.sources)
        return d


@dataclass(frozen=True)
class NewsIngestReport:
    received: int = 0
    created: int = 0
    duplicates_exact: int = 0
    duplicates_near: int = 0
    rejected: int = 0
    clusters_touched: int = 0
    alerts_raised: int = 0

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True)
class NewsSource:
    source_id: str
    name: str
    provider_id: str = ""
    reliability: str = "unrated"   # official-feed | aggregator | unrated
    added_at: str = ""
    last_ingest_at: str = ""
    item_count: int = 0
    status: str = "active"         # active | idle | disabled
