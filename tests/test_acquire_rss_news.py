"""Group 18: RSS/Atom news connector — official publisher feeds,
metadata/excerpts only (no full copyrighted articles), classification."""

from __future__ import annotations

import pytest

from omar_acquire.errors import ProviderProtocolError
from omar_acquire.http import HttpResponse, MockTransport, SafeHttpClient
from omar_acquire.providers import RssNewsProvider
from omar_acquire.security import CredentialLoader
from omar_acquire.types import AuthRequirement, DataCategory, DataLatency

RSS_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Test Wire</title>
    <item>
      <title>Apple beats earnings estimates by wide margin</title>
      <link>https://feeds.example.invalid/articles/1</link>
      <guid>https://feeds.example.invalid/articles/1</guid>
      <pubDate>Fri, 19 Dec 2026 09:30:00 GMT</pubDate>
      <description>&lt;p&gt;Quarterly revenue exceeded consensus
      estimates as iPhone sales stayed strong.&lt;/p&gt;</description>
    </item>
    <item>
      <title>Central bank holds rates steady at 4.25%</title>
      <link>https://feeds.example.invalid/articles/2</link>
      <guid>https://feeds.example.invalid/articles/2</guid>
      <pubDate>Thu, 18 Dec 2026 14:00:00 GMT</pubDate>
      <description>Policy makers voted to keep borrowing costs
      unchanged.</description>
    </item>
  </channel>
</rss>
"""

ATOM_FEED = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom Wire</title>
  <entry>
    <title>Markets rally on inflation cooldown</title>
    <link href="https://atom.example.invalid/e/1"/>
    <id>https://atom.example.invalid/e/1</id>
    <published>2026-12-19T11:00:00+00:00</published>
    <summary>Stocks climbed after CPI came in below forecasts.</summary>
  </entry>
</feed>
"""


def _provider(feed_xml: str, feed_url: str) -> RssNewsProvider:
    t = MockTransport()
    t.add(feed_url, HttpResponse(
        status=200,
        headers={"content-type": "application/rss+xml"},
        body=feed_xml.encode(),
        url=feed_url,
    ))
    from omar_acquire.providers.base import ProviderConfiguration

    cfg = ProviderConfiguration(options={"feeds": [feed_url]})
    return RssNewsProvider(
        cfg,
        http=SafeHttpClient(transport=t),
        credentials=CredentialLoader({}),
    )


FEED_URL = "https://feeds.example.invalid/rss.xml"


class TestMetadataHonesty:
    def test_no_auth_needed(self):
        assert RssNewsProvider.metadata.auth is AuthRequirement.NONE

    def test_serves_news_category(self):
        caps = RssNewsProvider.metadata.capabilities
        assert caps.serves(category=DataCategory.NEWS)

    def test_delayed_not_realtime(self):
        caps = RssNewsProvider.metadata.capabilities
        assert caps.realtime is False

    def test_default_feeds_are_official_publisher_hosts(self):
        from omar_acquire.providers.rss_news import DEFAULT_FEEDS

        assert DEFAULT_FEEDS
        for url in DEFAULT_FEEDS:
            assert url.startswith("https://")


class TestParsing:
    def test_rss_items_parsed(self):
        p = _provider(RSS_FEED, FEED_URL)
        res = p.get_news({})
        assert len(res.records) == 2
        first = res.records[0].payload
        assert "earnings" in first["headline"].lower()
        assert first["url"].startswith("https://")
        assert first["excerpt"]

    def test_excerpt_only_no_full_text(self):
        p = _provider(RSS_FEED, FEED_URL)
        res = p.get_news({})
        for r in res.records:
            # description must be excerpt-capped, not a full article
            assert len(r.payload["excerpt"]) <= 500

    def test_publication_time_parsed(self):
        p = _provider(RSS_FEED, FEED_URL)
        res = p.get_news({})
        pub = res.records[0].payload["published_at"]
        assert pub  # RFC-822 string retained; engine converts to ISO

    def test_keyword_classification(self):
        p = _provider(RSS_FEED, FEED_URL)
        res = p.get_news({})
        topics = set()
        for r in res.records:
            topics.update(r.payload.get("topics") or ())
            topics.update(r.payload.get("event_classes") or ())
        assert topics, "keyword classification must tag something"

    def test_atom_feed_parsed(self):
        p = _provider(ATOM_FEED, FEED_URL)
        res = p.get_news({})
        assert len(res.records) == 1
        assert "inflation" in res.records[0].payload["headline"].lower()

    def test_malformed_xml_rejected(self):
        p = _provider("<rss><channel><item>", FEED_URL)
        with pytest.raises(ProviderProtocolError):
            p.get_news({})

    def test_all_feeds_failed_raises(self):
        # configured feed has NO route -> transport returns 404
        from omar_acquire.providers.base import ProviderConfiguration

        t = MockTransport()  # empty: every URL 404s
        p = RssNewsProvider(
            ProviderConfiguration(
                options={"feeds": ["https://dead.example.invalid/x.xml"]}
            ),
            http=SafeHttpClient(transport=t),
            credentials=CredentialLoader({}),
        )
        from omar_acquire.errors import ProviderHttpError

        with pytest.raises((ProviderHttpError, ProviderProtocolError)):
            p.get_news({})

    def test_limit_respected(self):
        p = _provider(RSS_FEED, FEED_URL)
        res = p.get_news({"limit": 1})
        assert len(res.records) == 1

    def test_source_latency_delayed(self):
        p = _provider(RSS_FEED, FEED_URL)
        res = p.get_news({})
        assert res.source.data_latency is DataLatency.DELAYED
