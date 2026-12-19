"""omar_news — Group D: news & event intelligence.

Normalization, dedup, entity extraction (finance-linked),
sentiment with abstention, event taxonomy with confirmed-vs-rumor
classes, clustering/timeline, coverage, alerts, archive.
"""

from __future__ import annotations

from .alerts import AlertService
from .clustering import ClusterService
from .coverage import CoverageService
from .dedup import DedupService
from .events import classify, classify_category, classify_event_class
from .extraction import EntityExtractor
from .module import NewsModule
from .normalize import (
    item_id_for,
    jaccard,
    normalize_item,
    normalize_url,
    parse_published,
    title_tokens,
)
from .sentiment import SentimentAnalyzer
from .service import NewsService
from .sources import SourceService
from .store import NewsStore
from .types import (
    Cluster,
    Entity,
    EntityKind,
    EventCategory,
    EventClass,
    NewsIngestReport,
    NewsItem,
    NewsSource,
)

__all__ = [
    "NewsModule", "NewsService", "NewsStore",
    "SourceService", "AlertService", "CoverageService",
    "ClusterService", "DedupService", "SentimentAnalyzer",
    "EntityExtractor",
    "NewsItem", "NewsSource", "Cluster", "Entity", "EntityKind",
    "EventClass", "EventCategory", "NewsIngestReport",
    "normalize_item", "normalize_url", "parse_published",
    "item_id_for", "title_tokens", "jaccard",
    "classify", "classify_category", "classify_event_class",
]
