"""Group D — news intelligence: normalization, dedup, entities,
sentiment, event classes, clustering, alerts, coverage, archive."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack  # noqa: E402

from omar_news import (  # noqa: E402
    EventClass,
    NewsService,
    classify,
    normalize_url,
    parse_published,
)


def news_service(engine) -> NewsService:
    return engine.get_service("news.intelligence")


RAW_A = {
    "headline": "Nvidia beats estimates as AI chip demand surges",
    "url": "https://Example.com/story/ai-chip?utm_source=rss&utm_campaign=x",
    "publisher": "Example Wire",
    "published_at": "Wed, 04 Mar 2026 10:00:00 GMT",
    "excerpt": "Nvidia reported record revenue, beating analyst "
               "estimates on surging AI chip demand.",
    "guid": "guid-1",
    "topics": ["technology"],
    "related_instruments": [],
}


# ---------------------------------------------------------- normalization
def test_normalize_url_and_timestamps():
    u = normalize_url("https://Example.com/story/ai-chip/"
                      "?utm_source=rss&fbclid=abc&id=7#frag")
    assert u == "https://example.com/story/ai-chip?id=7"
    assert parse_published("Wed, 04 Mar 2026 10:00:00 GMT") == \
        "2026-03-04T10:00:00+00:00"
    assert parse_published("not a date") == ""
    assert parse_published(None) == ""
    # stable identity for the same URL across calls
    from omar_news import item_id_for
    a = item_id_for(url_norm=u, guid="", headline="x",
                    source_id="s", published_at="")
    b = item_id_for(url_norm=u, guid="", headline="y",
                    source_id="s", published_at="")
    assert a == b
    with pytest.raises(ValueError):
        from omar_news import normalize_item
        normalize_item({"url": "https://x"}, source_id="s")


# ------------------------------------------------------------------ ingest
def test_ingest_exact_and_near_duplicates(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "news"))
    try:
        news = news_service(engine)
        news.sources.register("wire1", "Wire One",
                              reliability="aggregator")
        r1 = news.ingest([RAW_A], source_id="wire1")
        assert r1.created == 1 and r1.received == 1

        # exact: same canonical URL (tracking params differ)
        same_url = dict(RAW_A)
        same_url["url"] = ("https://example.com/story/ai-chip"
                           "?utm_source=twitter")
        r2 = news.ingest([same_url], source_id="wire1")
        assert r2.created == 0 and r2.duplicates_exact == 1

        # near: same story, different URL + source
        near = dict(RAW_A)
        near["url"] = "https://other-publisher.com/nvidia-beats-estimates"
        near["guid"] = "guid-2"
        r3 = news.ingest([near], source_id="wire2")
        assert r3.duplicates_near == 1
        assert r3.created == 1          # kept, linked to same story

        # distinct story → new item + cluster
        other = dict(RAW_A)
        other["headline"] = "European banks face new capital rules"
        other["url"] = "https://other-publisher.com/ecb-capital"
        other["guid"] = "guid-3"
        r4 = news.ingest([other], source_id="wire2")
        assert r4.created == 1 and r4.duplicates_near == 0

        # headline-less record → rejected, never invented
        r5 = news.ingest([{"url": "https://x.com/1"}], source_id="wire1")
        assert r5.rejected == 1 and r5.created == 0

        # all items of one story share a cluster
        items = news.search(limit=50)
        clusters = {i["cluster_id"] for i in items}
        assert len(clusters) == 2
        # raw payload preserved verbatim
        row = news._store.get_item(items[0]["item_id"])  # noqa: SLF001
        assert '"headline"' in row["raw_json"]
        # coverage reflects observed facts
        cov = news.coverage.report()
        assert cov["items"] == 3
        assert cov["by_source"]["wire1"] == 1
        assert cov["by_source"]["wire2"] == 2
    finally:
        engine.stop()


# --------------------------------------------------------------- entities
def test_entity_extraction_links_to_finance(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "news"))
    try:
        fin = engine.get_service("finance.instruments")
        fin.register("NVDA", "equity", exchange="XNAS",
                     name="Nvidia Corporation", country="US")
        news = news_service(engine)
        news.ingest([RAW_A], source_id="wire1")
        items = news.search(limit=10)
        target = next(i for i in items if "Nvidia" in i["headline"])
        entities = news.entities(target["item_id"])
        kinds = {e.kind.value for e in entities}
        assert "company" in kinds
        company = next(e for e in entities
                       if e.kind.value == "company")
        assert company.instrument_id.endswith("XNAS:NVDA")
        # ticker pattern $NVDA resolves through the catalog
        news.ingest([{"headline": "Shares of $NVDA rally after hours",
                      "url": "https://wire1.com/nvda-rally",
                      "guid": "t1"}], source_id="wire1")
        items2 = news.search(query="rally", limit=10)
        ent2 = news.entities(items2[0]["item_id"])
        tick = [e for e in ent2 if e.kind.value == "ticker"]
        assert tick and tick[0].instrument_id.endswith("NVDA")
        # index + person patterns (no finance needed)
        news.ingest([{"headline":
                      "S&P 500 slips as CEO Jane Smith warns on "
                      "costs", "url": "https://wire1.com/spx",
                      "guid": "t2"}], source_id="wire1")
        items3 = news.search(query="slips", limit=10)
        ent3 = {e.kind.value for e in
                news.entities(items3[0]["item_id"])}
        assert "index" in ent3 and "person" in ent3
    finally:
        engine.stop()


# -------------------------------------------------------------- sentiment
def test_sentiment_scores_and_abstains():
    from omar_news import SentimentAnalyzer
    s = SentimentAnalyzer()
    pos = s.analyze("Profit surges as shares rally to record high")
    assert pos["score"] is not None and pos["score"] > 0
    neg = s.analyze("Shares plunge after fraud probe and lawsuit")
    assert neg["score"] is not None and neg["score"] < 0
    none = s.analyze("Company holds annual shareholder meeting")
    assert none["score"] is None and none["label"] == "uncovered"
    # negation flips polarity
    flipped = s.analyze("Profit did not fall despite misses")
    assert flipped["score"] is not None and flipped["score"] >= 0
    assert s.method == "lexicon_v1"


# ---------------------------------------------------- event classification
def test_event_taxonomy_confirmed_vs_rumor():
    confirmed = classify(
        "Company announces dividend; board declares payout")
    assert confirmed["event_class"] == EventClass.CONFIRMED.value
    assert confirmed["event_category"] == "dividend"

    rumor = classify(
        "Sources say firm is considering a bid for rival")
    assert rumor["event_class"] == EventClass.RUMOR.value
    assert rumor["event_category"] == "ma"

    # hedged + officialese together → unverified (never resolved
    # silently in either direction)
    both = classify(
        "Company reportedly exploring sale; filing confirms talks")
    assert both["event_class"] == EventClass.UNVERIFIED.value

    spec = classify("Analysts expect revenue could rise 10%")
    assert spec["event_class"] == EventClass.SPECULATIVE.value

    plain = classify("Company holds annual shareholder meeting")
    assert plain["event_class"] == EventClass.UNVERIFIED.value
    assert plain["event_category"] == "other"
    assert "sourcing quality" in plain["disclaimer"]


# ------------------------------------------------------ clustering/timeline
def test_clustering_timeline_and_class_upgrade(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "news"))
    try:
        news = news_service(engine)
        base = {"url": "https://w.com/a", "guid": "c1"}
        news.ingest([{"headline":
                      "Rumors swirl as company reportedly explores "
                      "a sale", **base}], source_id="wire1")
        news.ingest([{"headline":
                      "Company officially announces sale of unit "
                      "to buyer", "url": "https://w.com/b",
                      "guid": "c2"}], source_id="wire2")
        clusters = news.clusters.list_clusters()
        # two different stories (titles differ) → ≥1 clusters; the
        # second item forms its own cluster unless similar — assert
        # timeline works on the confirmed one
        confirmed = [c for c in clusters
                     if c.event_class == "confirmed"]
        assert confirmed, "confirmed cluster expected"
        tl = news.timeline(confirmed[0].cluster_id)
        assert tl["entries"] and tl["entries"][0]["headline"]
        assert "published_at" in tl["entries"][0]
        # class upgrade: ingest near-dup rumor into confirmed story
        news.ingest([{"headline":
                      "Company officially announces sale of unit "
                      "to buyer", "url": "https://mirror.com/sale",
                      "guid": "c3"}], source_id="wire3")
        cl = news.clusters.get(confirmed[0].cluster_id)
        assert cl.event_class == "confirmed"
        assert cl.item_count >= 1
        assert "wire3" in cl.sources
    finally:
        engine.stop()


# ------------------------------------------------------------------ alerts
def test_alert_rules_fire_deterministically(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "news"))
    try:
        news = news_service(engine)
        news.alerts.add_rule("hack-watch", keywords=["ransomware"],
                             severity="critical")
        news.alerts.add_rule("big-move",
                             min_abs_sentiment=0.9,
                             severity="warning")
        r = news.ingest([{"headline":
                          "Hospital hit by ransomware, systems down",
                          "url": "https://w.com/hack",
                          "guid": "h1"}], source_id="wire1")
        assert r.alerts_raised >= 1
        alerts = news.alerts.list_alerts(rule_id="hack-watch")
        assert len(alerts) == 1
        assert alerts[0]["severity"] == "critical"
        # re-ingest of same URL → no duplicate alert
        r2 = news.ingest([{"headline":
                           "Hospital hit by ransomware, systems down",
                           "url": "https://w.com/hack",
                           "guid": "h1"}], source_id="wire1")
        assert r2.duplicates_exact == 1
        assert len(news.alerts.list_alerts(rule_id="hack-watch")) == 1
        # invalid rules rejected
        with pytest.raises(ValueError):
            news.alerts.add_rule("empty")
        with pytest.raises(ValueError):
            news.alerts.add_rule("bad", keywords=["x"],
                                 severity="extreme")
    finally:
        engine.stop()


# ------------------------------------------------- sources/coverage/archive
def test_sources_coverage_archive_and_restore(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "news"))
    try:
        news = news_service(engine)
        with pytest.raises(ValueError):
            news.sources.register("", "")
        with pytest.raises(ValueError):
            news.sources.register("s", "S", reliability="magic")
        news.sources.register("official", "Company IR",
                              reliability="official-feed")
        # health before any ingest → unknown, never a fake %
        h0 = news.sources.health("official")
        assert h0["status"] == "unknown"
        news.ingest([{"headline": "Company files annual report",
                      "url": "https://ir.com/10k", "guid": "i1"}],
                    source_id="official")
        h1 = news.sources.health("official")
        assert h1["status"] == "healthy"
        assert h1["item_count"] == 1
        src = news.sources.get("official")
        assert src.reliability == "official-feed"

        cov = news.coverage.report()
        assert cov["items"] == 1
        assert "official" in cov["sources_registered"]
        assert cov["sentiment_coverage"] is not None
        assert any("no " in n or "observed" in n
                   for n in cov["notes"])

        # archive: old items leave the default search, never deleted
        res = news.archive(before="2999-01-01T00:00:00+00:00")
        assert res["archived"] == 1
        assert news.search() == []
        assert news.search(include_archived=True) != []
        assert news.restore(
            news.search(include_archived=True)[0]["item_id"]) is True
        assert len(news.search()) == 1
        # unregistered-but-observed sources are flagged
        news.ingest([{"headline": "Fresh story about markets",
                      "url": "https://anon.com/x", "guid": "x1"}],
                    source_id="anon-wire")
        cov2 = news.coverage.report()
        assert "anon-wire" in cov2["sources_unregistered_observed"]
    finally:
        engine.stop()


# ------------------------------------------------------------------ search
def test_search_filters(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "news"))
    try:
        news = news_service(engine)
        news.ingest([
            {"headline": "Fed raises rates by 25 basis points",
             "url": "https://w.com/fed", "guid": "f1"},
            {"headline": "Retailer beats earnings expectations",
             "url": "https://w.com/ret", "guid": "f2"},
        ], source_id="wire1")
        macro = news.search(event_category="macro")
        assert len(macro) == 1
        assert "Fed" in macro[0]["headline"]
        q = news.search(query="earnings")
        assert len(q) == 1
        rumor = news.search(event_class="rumor")
        assert rumor == []
    finally:
        engine.stop()


# ---------------------------------------------------------------- lifecycle
def test_news_module_lifecycle_and_health(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "news"))
    try:
        assert engine.get_service("news.sources") is not None
        assert engine.get_service("news.alerts") is not None
        assert engine.get_service("news.coverage") is not None
        comp = engine.health().component("module.news.intelligence")
        assert comp is not None and comp.status.value == "OK"
        news = news_service(engine)
        news.ingest([RAW_A], source_id="wire1")
        comp2 = engine.health().component("module.news.intelligence")
        assert comp2.status.value == "OK"
        assert "items=1" in comp2.message
    finally:
        engine.stop()
