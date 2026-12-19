"""RSS/Atom news connector for official publisher feeds.

Standard RSS 2.0 / Atom feeds are permitted public distribution
channels. Feeds are CONFIGURED (list of URLs) — no feed is invented;
the default list contains one feed verified live on 2026-12-19
(MarketWatch top stories, Dow Jones official RSS).

Parsing: stdlib ``xml.etree.ElementTree`` only. Only metadata,
permitted excerpts and links are stored — full articles are never
fetched or reproduced. Topic/event classification is rule-based
keyword matching (explicitly not AI).
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ..errors import ProviderProtocolError, RequestValidationError
from ..types import (
    AssetClass,
    AuthRequirement,
    DataCategory,
    DataLatency,
    Frequency,
    ProviderResult,
    RawRecord,
    RateLimitSpec,
    VerificationInfo,
)
from .base import (
    DataProvider,
    ProviderCapabilities,
    ProviderConfiguration,
    ProviderMetadata,
    classify_http_status,
)

DEFAULT_FEEDS: tuple[str, ...] = (
    # verified live 2026-12-19 via fetch (official Dow Jones RSS)
    "https://feeds.content.dowjones.io/public/rss/mw_topstories",
)

_EVENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "earnings": ("earnings", "eps", "quarterly results", "profits"),
    "mergers_acquisitions": ("merger", "acquisition", "acquires",
                             "takeover", "buyout"),
    "management_changes": ("ceo", "cfo", "appoints", "resigns",
                           "steps down", "named chairman"),
    "regulatory": ("sec ", "regulator", "antitrust", "fine", "lawsuit "
                   "filed", "investigation"),
    "product": ("launches", "unveils", "new product", "release"),
    "legal": ("court", "ruling", "verdict", "settlement", "lawsuit"),
    "monetary_policy": ("rate cut", "rate hike", "fed holds",
                        "central bank", "policy rate", "fomc"),
    "economic_announcement": ("cpi", "inflation report", "jobs report",
                              "unemployment", "gdp report"),
    "geopolitical": ("sanctions", "war", "tariffs", "trade talks"),
}

_TOPIC_KEYWORDS: dict[str, tuple[str, ...]] = {
    "markets": ("stocks", "s&p 500", "nasdaq", "dow", "bond market",
                "markets"),
    "crypto": ("bitcoin", "ethereum", "crypto", "token"),
    "forex": ("dollar", "euro", "currency", "forex"),
    "economy": ("economy", "inflation", "growth", "recession"),
    "earnings": ("earnings", "revenue", "eps"),
}

_INSTRUMENT_RE = re.compile(
    r"\b(?P<sym>[A-Z]{2,6})(?:\.US)?\b"
)


class RssNewsProvider(DataProvider):
    metadata = ProviderMetadata(
        provider_id="rss_news",
        name="RSS/Atom News Feeds",
        version="1.0",
        description="Official publisher RSS/Atom feeds (metadata + excerpts)",
        capabilities=ProviderCapabilities(
            asset_classes=frozenset(AssetClass),
            data_categories=frozenset({DataCategory.NEWS}),
            intervals=frozenset(),
            historical=False,
            realtime=False,
            latency=DataLatency.DELAYED,
            update_frequency=Frequency.INTRADAY,
            supports_batch=True,
            supports_incremental=True,
        ),
        auth=AuthRequirement.NONE,
        rate_limit=RateLimitSpec(
            requests=2, per_seconds=5.0, daily_limit=200,
            concurrency=1, documented=False,
            note="courtesy polling of publisher feeds — no aggressive fetch",
        ),
        licensing=(
            "Feed content per publisher terms: metadata, titles and "
            "short excerpts with links; full articles NOT reproduced"
        ),
        limitations=(
            "feed list is configuration — no directory crawl",
            "classification is keyword-based (not AI)",
            "instrument tagging is heuristic symbol matching only",
            "historical depth limited to what the feed retains",
        ),
        verification=VerificationInfo(
            docs_url=(
                "https://feeds.content.dowjones.io/public/rss/"
                "mw_topstories"
            ),
            docs_verified_on="2026-12-19",
            live_verified=True,
            live_note=(
                "default feed verified live via fetch 2026-12-19 "
                "(real RSS 2.0 content); engine-side egress unavailable "
                "in sandbox — client path untested from runtime"
            ),
        ),
        homepage="https://www.marketwatch.com/",
    )

    def __init__(
        self,
        config: ProviderConfiguration | None = None,
        *,
        http: Any = None,
        credentials: Any = None,
    ) -> None:
        super().__init__(config, http=http, credentials=credentials)
        feeds = (config.options.get("feeds") if config else None) or []
        self.feeds: list[str] = [str(f) for f in feeds] or list(
            DEFAULT_FEEDS
        )
        for f in self.feeds:
            if not f.startswith(("https://", "http://")):
                raise RequestValidationError(
                    "feed url must be http(s)",
                    context={"feed": f[:80]},
                )

    def get_news(self, query: Mapping[str, Any]) -> ProviderResult:
        self.require_configured()
        limit = int(query.get("limit", 50) or 50)
        recs: list[RawRecord] = []
        errors: list[str] = []
        for feed_url in self.feeds:
            try:
                recs.extend(self._parse_feed(feed_url, limit=limit))
            except Exception as exc:  # noqa: BLE001 - isolate feed failures
                errors.append(f"{feed_url}: {type(exc).__name__}")
        if not recs and errors:
            raise ProviderProtocolError(
                "all news feeds failed",
                context={"provider_id": self.provider_id,
                         "errors": errors[:5]},
            )
        self.record_success()
        from ..types import SourceMeta

        return ProviderResult(
            records=tuple(recs[:limit]),
            source=SourceMeta(
                provider_id=self.provider_id,
                source_ref="rss://" + ";".join(
                    u.split("/")[-1] for u in self.feeds
                )[:80],
                retrieved_at=datetime.now(timezone.utc).isoformat(),
                data_latency=DataLatency.DELAYED,
                attribution="publisher RSS — metadata/excerpts only",
            ),
        )

    def _parse_feed(self, url: str, *, limit: int) -> list[RawRecord]:
        resp = self.http.get(url, accept="application/rss+xml, "
                             "application/atom+xml, application/xml, "
                             "text/xml")
        classify_http_status(resp, provider_id=self.provider_id, url=url)
        try:
            root = ET.fromstring(resp.body)
        except ET.ParseError as exc:
            raise ProviderProtocolError(
                "feed is not well-formed XML",
                context={"provider_id": self.provider_id},
            ) from exc
        tag = root.tag.lower()
        items: list[ET.Element] = []
        if tag.endswith("rss") or tag.endswith("rdf"):
            items = root.findall(".//item")
        elif tag.endswith("feed"):
            items = root.findall(".//{http://www.w3.org/2005/Atom}entry")
        out: list[RawRecord] = []
        for item in items[:limit]:
            title = _text(item, "title")
            link = _text(item, "link") or _attr(
                item, "{http://www.w3.org/2005/Atom}href"
            )
            guid = _text(item, "guid") or _text(
                item, "{http://www.w3.org/2005/Atom}id"
            ) or link
            pub = (
                _text(item, "pubDate")
                or _text(item, "{http://www.w3.org/2005/Atom}published")
                or _text(item, "{http://www.w3.org/2005/Atom}updated")
            )
            desc = _text(item, "description") or _text(
                item, "{http://www.w3.org/2005/Atom}summary"
            )
            if not title:
                continue
            excerpt = re.sub(r"<[^>]+>", " ", desc or "")
            excerpt = re.sub(r"\s+", " ", excerpt).strip()[:500]
            payload = {
                "headline": title.strip(),
                "url": (link or "").strip(),
                "publisher": "",
                "published_at": pub or None,
                "excerpt": excerpt,
                "guid": guid,
                "language": "",
                "topics": _classify(_TOPIC_KEYWORDS, f"{title} {excerpt}"),
                "event_classes": _classify(
                    _EVENT_KEYWORDS, f"{title} {excerpt}"
                ),
                "related_instruments": _guess_instruments(
                    f"{title} {excerpt}"
                ),
                "source_reliability": "publisher-official-feed",
            }
            out.append(RawRecord(payload=payload))
        return out


_ATOM_NS = "{http://www.w3.org/2005/Atom}"


def _text(item: ET.Element, path: str) -> str:
    el = item.find(path)
    if el is None and not path.startswith("{"):
        # Atom children are namespace-qualified; retry with the Atom ns
        el = item.find(f"{_ATOM_NS}{path}")
    if el is None or el.text is None:
        return ""
    return el.text.strip()


def _attr(item: ET.Element, name: str) -> str:
    return (item.get(name) or "").strip()


def _classify(
    table: Mapping[str, tuple[str, ...]], text: str
) -> list[str]:
    lowered = text.lower()
    return sorted(
        cat for cat, words in table.items()
        if any(w in lowered for w in words)
    )


def _guess_instruments(text: str) -> list[str]:
    """Heuristic UPPERCASE ticker detection — explicitly documented as
    heuristic; only 2-6 letter all-caps tokens, deduplicated."""
    seen: list[str] = []
    for m in _INSTRUMENT_RE.finditer(text):
        sym = m.group("sym")
        if sym in ("THE", "AND", "FOR", "CEO", "CFO", "SEC", "IPO",
                   "GDP", "CPI", "ETF", "US", "EU", "AI"):
            continue
        if sym not in seen:
            seen.append(sym)
    return seen[:10]


def article_id(url: str, guid: str) -> str:
    """Stable id for duplicate detection across refreshes."""
    basis = guid or url
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:24]


__all__ = ["RssNewsProvider", "DEFAULT_FEEDS", "article_id"]
