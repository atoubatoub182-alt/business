"""Temporal truth: as-of queries, look-ahead, snapshots, revisions."""

from __future__ import annotations

from evidence_utils import close, make_evidence_engine, market_evidence, ts

from omar_evidence import EvidenceQueryMode, EvidenceType


def test_as_of_published_by_excludes_future(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="wire_a", close="100.00",
                        day="2026-12-10",
                        published=ts(-60 * 24 * 8),
                        acquired=ts(-60 * 24 * 8))
        market_evidence(mod, source_id="wire_a", close="101.00",
                        day="2026-12-17",
                        published=ts(-60), acquired=ts(-60))
        # 3 days ago: only the older publication exists
        visible = mod.temporal.as_of(
            ts(-60 * 24 * 3), mode=EvidenceQueryMode.PUBLISHED_BY)
        assert len(visible) == 1
        assert visible[0].payload["close"] == "100.00"
        # now: both visible
        everything = mod.temporal.as_of(
            ts(0), mode=EvidenceQueryMode.PUBLISHED_BY)
        assert len(everything) == 2
    finally:
        close(engine)


def test_possessed_by_uses_acquisition_time(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        # published earlier, acquired later (ingest lag)
        market_evidence(mod, source_id="wire_a", close="50.00",
                        day="2026-12-01",
                        published=ts(-60 * 24 * 20),
                        acquired=ts(-60 * 24 * 2))
        before_ingest = mod.temporal.as_of(
            ts(-60 * 24 * 5), mode=EvidenceQueryMode.POSSESSED_BY)
        assert before_ingest == []  # we did not hold it yet
        after_ingest = mod.temporal.as_of(
            ts(-60), mode=EvidenceQueryMode.POSSESSED_BY)
        assert len(after_ingest) == 1
        # but it was PUBLIC before we possessed it
        published_view = mod.temporal.as_of(
            ts(-60 * 24 * 5), mode=EvidenceQueryMode.PUBLISHED_BY)
        assert len(published_view) == 1
    finally:
        close(engine)


def test_snapshot_reproducible_and_stored(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, close="100.00", day="2026-12-17")
        snap = mod.temporal.snapshot("equity:NASDAQ:AAPL", ts(0))
        assert snap["evidence_ids"]
        assert snap["digest"]
        # same inputs → same snapshot id (idempotent)
        again = mod.temporal.snapshot("equity:NASDAQ:AAPL", ts(0))
        assert again["snapshot_id"] == snap["snapshot_id"]
        fetched = mod.temporal.get_snapshot(snap["snapshot_id"])
        assert fetched["evidence_ids"] == snap["evidence_ids"]
        # different instant → different snapshot
        later = mod.temporal.snapshot("equity:NASDAQ:AAPL", ts(60 * 24))
        assert later["snapshot_id"] != snap["snapshot_id"]
    finally:
        close(engine)


def test_no_lookahead_in_historical_assessment(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, close="100.00",
                        published=ts(-60), acquired=ts(-60))
        claim, _ = mod.claims.create(
            text="AAPL close 100", category="market_data",
            subject="equity:NASDAQ:AAPL", predicate="close",
            value="100.00", currency="USD",
            period_start="2026-12-17T00:00:00+00:00",
            period_end="2026-12-17T23:59:59+00:00")
        # future evidence arrives later
        market_evidence(mod, close="70.00", day="2026-12-18",
                        published=ts(60 * 24), acquired=ts(60 * 24))
        # historical view yesterday: only the 100 evidence counts
        hist = mod.temporal.historical_assess(claim, ts(0))
        assert hist.supporting_ids
        assert all("70" not in str(mod.evidence.get(
            e).payload.get("close")) for e in hist.supporting_ids)
        # present-day view sees both → dispute/contradiction appears
        now = mod.temporal.historical_assess(
            claim, ts(60 * 24 + 60))
        assert now.contradicting_ids or now.conflicts
    finally:
        close(engine)


def test_revision_chain(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = mod.record_evidence(
            evidence_type=EvidenceType.ECONOMIC_INDICATOR,
            source_id="ecb",
            payload={"indicator": "gdp", "region": "EA",
                     "period": "2026-Q2", "value": "0.3"},
            acquired_at=ts(-60 * 24 * 30),
            published_at=ts(-60 * 24 * 30),
            subject="gdp:EA", metric="gdp", value="0.3",
            period="2026-Q2")
        mod.evidence.revise(rec.evidence_id,
                            payload={"indicator": "gdp", "region": "EA",
                                     "period": "2026-Q2", "value": "0.4"},
                            change_summary="second estimate")
        chain = mod.temporal.revision_chain(rec.evidence_id)
        assert chain["current_version"] == 2
        assert len(chain["revisions"]) >= 2
        # first revision preserves the original value
        assert chain["revisions"][0]["snapshot"]["payload"]["value"] \
            == "0.3"
        assert chain["revisions"][-1]["snapshot"]["payload"]["value"] \
            == "0.4"
    finally:
        close(engine)


def test_changes_between_snapshots(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="wire_a", close="100.00",
                        day="2026-12-10",
                        published=ts(-60 * 24 * 8),
                        acquired=ts(-60 * 24 * 8))
        market_evidence(mod, source_id="wire_b", close="101.00",
                        day="2026-12-17",
                        published=ts(-60), acquired=ts(-60))
        diff = mod.temporal.changes_between(
            "equity:NASDAQ:AAPL", ts(-60 * 24 * 3), ts(0))
        assert len(diff["added"]) == 1
        assert diff["removed"] == []
        assert diff["from"] < diff["to"]
    finally:
        close(engine)


def test_lookahead_impossible_by_query_filter(tmp_path):
    """Structural: as_of never returns future-published rows."""
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, close="1.00", published=ts(60 * 24),
                        acquired=ts(60 * 24))
        assert mod.temporal.as_of(ts(0)) == []
        assert mod.temporal.as_of(ts(60 * 24 * 2)) != []
    finally:
        close(engine)
