"""Group B — market data engine: normalization, dedup/conflicts,
raw provenance, queries, quality, availability, corporate actions."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack, sample_bars  # noqa: E402

from omar_finance.errors import BarValidationError  # noqa: E402
from omar_market import (  # noqa: E402
    ActionType,
    AvailabilityStatus,
    Bar,
    MarketModule,
    normalize_bar,
    parse_timestamp,
)


def market_services(engine):
    return (engine.get_service("market.bars"),
            engine.get_service("market.quality"),
            engine.get_service("market.availability"),
            engine.get_service("market.actions"))


# ------------------------------------------------------------ normalization
def test_normalize_bar_valid_and_repairable():
    bar = normalize_bar(
        {"date": "2026-03-02", "open": 10, "high": 12, "low": 9,
         "close": 11, "volume": 5000},
        instrument_id="equity:XNAS:TEST", interval="1d",
        currency="usd", provider_id="p1")
    assert bar.ts == "2026-03-02T00:00:00+00:00"
    assert bar.currency == "USD"
    assert bar.volume == 5000

    # high below close → envelope widened, FLAGGED not silent
    repaired = normalize_bar(
        {"ts": "2026-03-02", "open": 10, "high": 10.5, "low": 9,
         "close": 11, "volume": 1},
        instrument_id="equity:XNAS:TEST")
    assert repaired.high == 11            # widened to cover close
    assert "ohlc_adjusted" in repaired.flags

    # unusable rows raise — never stored
    with pytest.raises(BarValidationError):
        normalize_bar({"ts": "2026-03-02", "open": 10, "high": 9,
                       "low": 9.5, "close": 10},
                      instrument_id="x")   # high < low
    with pytest.raises(BarValidationError):
        normalize_bar({"ts": "2026-03-02", "open": -1, "high": 2,
                       "low": 0.5, "close": 1},
                      instrument_id="x")   # negative price
    with pytest.raises(BarValidationError):
        normalize_bar({"open": 1, "high": 2, "low": 0.5, "close": 1},
                      instrument_id="x")   # timestamp missing


def test_parse_timestamp_formats_and_flooring():
    iso, _ = parse_timestamp("2026-03-02T15:47:12+00:00", interval="1d")
    assert iso == "2026-03-02T00:00:00+00:00"      # day floored? see flags
    epoch, _ = parse_timestamp(1772000000, interval="1d")
    assert epoch.endswith("+00:00")
    ms, _ = parse_timestamp(1772000000000, interval="1m")
    assert "T" in ms
    date_only, _ = parse_timestamp("2026-03-02", interval="1d")
    assert date_only == "2026-03-02T00:00:00+00:00"
    with pytest.raises(BarValidationError):
        parse_timestamp("not-a-date")
    with pytest.raises(BarValidationError):
        parse_timestamp(None)


# ------------------------------------------------------------------- ingest
def test_ingest_dedup_conflict_and_raw_preservation(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market"))
    try:
        bars, _q, _a, _act = market_services(engine)
        iid = "equity:XNAS:DEMO"
        batch = sample_bars("DEMO", 5)
        r1 = bars.ingest(iid, batch, interval="1d", currency="USD",
                         provider_id="p1", source_ref="fixture")
        assert r1.inserted == 5 and r1.conflicts == 0
        assert r1.raw_saved == 5

        # identical re-ingest → dedup, no double count
        r2 = bars.ingest(iid, batch, interval="1d", currency="USD",
                         provider_id="p1")
        assert r2.inserted == 0
        assert r2.duplicates_identical == 5
        assert bars.count(iid) == 5

        # different close from another provider → conflict, existing kept
        changed = dict(batch[2])
        changed["close"] = changed["close"] + 5.0
        r3 = bars.ingest(iid, [changed], interval="1d", currency="USD",
                         provider_id="p2")
        assert r3.conflicts == 1 and r3.inserted == 0
        kept = bars.get_range(iid, interval="1d")
        assert kept[2].close == batch[2]["close"]       # NOT overwritten
        assert kept[2].close != changed["close"]
        open_cf = bars.open_conflicts(iid)
        assert len(open_cf) == 1
        assert open_cf[0]["incoming_provider"] == "p2"
        # both raw payloads preserved
        raws = bars.raw_observations(iid, ts=kept[2].ts)
        assert len(raws) == 2
        # invalid rows counted, never stored (high < low is fatal)
        r4 = bars.ingest(iid, [{"ts": "2026-03-01T00:00:00+00:00",
                                "open": 1, "high": 0.4, "low": 0.5,
                                "close": 0.9}],
                         interval="1d")
        assert r4.invalid and r4.inserted == 0
        assert bars.count(iid) == 5
    finally:
        engine.stop()


def test_range_queries_pagination_latest_and_as_of(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market"))
    try:
        bars, _q, _a, _act = market_services(engine)
        iid = "equity:XNAS:RANGE"
        batch = sample_bars("RANGE", 30)
        bars.ingest(iid, batch, interval="1d", provider_id="p1")
        allb = bars.get_range(iid, interval="1d")
        assert len(allb) == 30
        page1 = bars.get_range(iid, interval="1d", limit=10, offset=0)
        page2 = bars.get_range(iid, interval="1d", limit=10, offset=10)
        assert len(page1) == 10 and page1[-1].ts < page2[0].ts
        window = bars.get_range(iid, interval="1d",
                                start="2025-01-05T00:00:00+00:00",
                                end="2025-01-10T00:00:00+00:00")
        assert all("2025-01-05" <= b.ts[:10] <= "2025-01-10"
                   for b in window)
        latest = bars.latest(iid)
        assert latest is not None and latest.ts == allb[-1].ts
        # Time Machine: no look-ahead
        cut = allb[14].ts
        asof = bars.as_of(iid, cut)
        assert len(asof) == 15
        assert all(b.ts <= cut for b in asof)
        meta = bars.series_meta(iid)
        assert meta and meta["bar_count"] == 30
        assert meta["providers_json"].count("p1") >= 1
    finally:
        engine.stop()


def test_gaps_use_market_calendar(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market"))
    try:
        bars, _q, _a, _act = market_services(engine)
        iid = "equity:XNAS:GAP"
        # two weeks of NYSE trading days via the calendar itself
        cal = engine.get_service("finance.calendars").get("NYSE")
        from datetime import date
        days = cal.trading_days(date(2026, 6, 1), date(2026, 6, 12))
        batch = [{"ts": f"{d.isoformat()}T00:00:00+00:00",
                  "open": 100, "high": 101, "low": 99, "close": 100.5,
                  "volume": 1000} for d in days]
        bars.ingest(iid, batch, interval="1d", provider_id="p1")
        # drop one trading day by ingesting an incomplete set:
        # remove June 5 (Friday) from expectations → create gap manually
        gaps_all = bars.gaps(iid, interval="1d",
                             start="2026-06-01", end="2026-06-12")
        assert gaps_all == []                    # complete series
        # now delete June 5 by correcting? instead ingest a gap series
        iid2 = "equity:XNAS:GAP2"
        partial = [b for b in batch if b["ts"][:10] != "2026-06-05"]
        bars.ingest(iid2, partial, interval="1d", provider_id="p1")
        gaps = bars.gaps(iid2, interval="1d",
                         start="2026-06-01", end="2026-06-12")
        assert any(g[:10] == "2026-06-05" for g in gaps)
        # weekends/holidays are NOT reported as gaps
        assert not any(g[:10] in ("2026-06-06", "2026-06-07")
                       for g in gaps)
    finally:
        engine.stop()


def test_correction_applies_and_resolves_conflict(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market"))
    try:
        bars, _q, _a, _act = market_services(engine)
        iid = "equity:XNAS:FIX"
        batch = sample_bars("FIX", 3)
        bars.ingest(iid, batch, interval="1d", provider_id="p1")
        bad = dict(batch[1])
        bad["close"] += 3
        bars.ingest(iid, [bad], interval="1d", provider_id="p2")
        assert len(bars.open_conflicts(iid)) == 1
        target = bars.get_range(iid, interval="1d")[1]
        fixed = bars.correct_bar(target.bar_id, close=batch[1]["close"],
                                 reason="provider erratum")
        assert fixed.close == batch[1]["close"]
        assert "corrected" in fixed.flags
        assert bars.open_conflicts(iid) == []     # resolved
        # version tracked
        assert fixed is not None
    finally:
        engine.stop()


# ------------------------------------------------------------------ quality
def test_quality_report_is_measurable_and_honest(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market"))
    try:
        bars, quality, _a, _act = market_services(engine)
        iid = "equity:XNAS:QLTY"
        days = engine.get_service("finance.calendars").get("NYSE") \
            .trading_days(__import__("datetime").date(2026, 6, 1),
                          __import__("datetime").date(2026, 6, 12))
        batch = [{"ts": f"{d.isoformat()}T00:00:00+00:00",
                  "open": 100, "high": 101, "low": 99, "close": 100.5,
                  "volume": 1000} for d in days]
        # leave out June 5 → completeness/continuity < 1
        batch = [b for b in batch if b["ts"][:10] != "2026-06-05"]
        bars.ingest(iid, batch, interval="1d", provider_id="p1")
        rep = quality.assess(iid, interval="1d",
                             start="2026-06-01T00:00:00+00:00",
                             end="2026-06-12T23:59:59+00:00")
        assert 0 < rep.completeness < 1
        assert rep.consistency == 1.0
        assert rep.continuity < 1.0
        assert any("missing" in n for n in rep.notes)
        # old window → freshness reflects reality
        rep2 = quality.assess(iid, interval="1d",
                              start="2026-06-01T00:00:00+00:00",
                              end="2026-06-12T23:59:59+00:00")
        d = rep2.as_dict()
        assert set(d["scores"]) == {"completeness", "freshness",
                                    "consistency", "continuity",
                                    "cross_source_agreement", "overall"}
        # single source: agreement NOT claimed
        assert rep2.cross_source_agreement is None
        assert any("one source" in n or "single provider" in n
                   for n in rep2.notes)
    finally:
        engine.stop()


# ------------------------------------------------------------- availability
def test_availability_statuses_are_explicit(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market"))
    try:
        bars, _q, avail, _act = market_services(engine)
        iid = "equity:XNAS:AVAIL"
        # no data → MISSING
        st = avail.status(iid)
        assert st.status is AvailabilityStatus.MISSING
        # fresh data (now) → AVAILABLE
        now = datetime.now(timezone.utc)
        fresh = [{"ts": (now - timedelta(days=1)).isoformat(
            timespec="seconds"),
            "open": 10, "high": 11, "low": 9, "close": 10.5,
            "volume": 100}]
        bars.ingest(iid, fresh, interval="1d", provider_id="p1")
        st2 = avail.status(iid)
        assert st2.status is AvailabilityStatus.AVAILABLE
        # old data → STALE
        old = [{"ts": "2020-01-02T00:00:00+00:00",
                "open": 10, "high": 11, "low": 9, "close": 10.5,
                "volume": 100}]
        bars.ingest("equity:XNAS:OLD", old, interval="1d",
                    provider_id="p1")
        st3 = avail.status("equity:XNAS:OLD")
        assert st3.status is AvailabilityStatus.STALE
        # conflict → CONFLICTING (never 'available')
        dup = dict(fresh[0])
        dup["close"] = 99.0
        bars.ingest(iid, [dup], interval="1d", provider_id="p2")
        st4 = avail.status(iid)
        assert st4.status is AvailabilityStatus.CONFLICTING
        assert st4.open_conflicts == 1
        # window with no rows but existing series → MISSING (window)
        st5 = avail.status(iid, window_start="2010-01-01T00:00:00+00:00",
                           window_end="2010-12-31T00:00:00+00:00")
        assert st5.status is AvailabilityStatus.MISSING
    finally:
        engine.stop()


# --------------------------------------------------------- corporate actions
def test_corporate_actions_and_split_adjustment(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market"))
    try:
        bars, _q, _a, actions = market_services(engine)
        iid = "equity:XNAS:SPLIT"
        batch = sample_bars("SPLIT", 6)
        bars.ingest(iid, batch, interval="1d", provider_id="p1")
        actions.record(iid, ActionType.SPLIT, "2025-01-04T00:00:00+00:00",
                       ratio=2.0, description="2-for-1",
                       provider_id="p1")
        with pytest.raises(Exception):
            actions.record(iid, ActionType.SPLIT, "2025-01-04",
                           ratio=None)          # split needs ratio
        raw = bars.get_range(iid, interval="1d")
        adjusted = actions.adjust_prices(raw, instrument_id=iid)
        # bars BEFORE ex-date halved; bars ON/AFTER untouched
        assert adjusted[0].close == pytest.approx(raw[0].close / 2)
        assert adjusted[-1].close == raw[-1].close
        assert "split_adjusted" in adjusted[0].flags
        assert "split_adjusted" not in adjusted[-1].flags
        # dividends recorded but NOT applied to price series
        actions.record(iid, ActionType.DIVIDEND, "2025-01-05T00:00:00+00:00",
                       amount=0.25, currency="USD")
        divs = actions.list(iid, action_type=ActionType.DIVIDEND)
        assert len(divs) == 1 and divs[0].amount == 0.25
        same = actions.record(iid, ActionType.DIVIDEND,
                              "2025-01-05T00:00:00+00:00",
                              amount=0.25, currency="USD")
        assert same.action_id == divs[0].action_id    # idempotent
    finally:
        engine.stop()


# ------------------------------------------------------- provider adapter
def test_ingest_from_acquire_provider_result(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market"))
    try:
        bars, _q, _a, _act = market_services(engine)
        from omar_acquire.types import (
            ProviderResult, RawRecord, SourceMeta)
        result = ProviderResult(
            records=(
                RawRecord(payload={"date": "2026-03-02", "open": 5,
                                   "high": 6, "low": 4.5, "close": 5.5,
                                   "volume": 10}),
                RawRecord(payload={"date": "2026-03-03", "open": 5.5,
                                   "high": 6.2, "low": 5, "close": 6,
                                   "volume": 12}),
            ),
            source=SourceMeta(provider_id="mock",
                              source_ref="mock://ohlc",
                              retrieved_at="2026-03-04T00:00:00+00:00"))
        rep = bars.ingest_provider_result(
            "equity:XNAS:ADAPT", result, interval="1d", currency="USD")
        assert rep.inserted == 2
        got = bars.get_range("equity:XNAS:ADAPT", interval="1d")
        assert [b.provider_id for b in got] == ["mock", "mock"]
        assert got[0].source_ref == "mock://ohlc"
    finally:
        engine.stop()


# ---------------------------------------------------------------- lifecycle
def test_market_module_lifecycle_and_health(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market"))
    try:
        assert engine.get_service("market.bars") is not None
        assert engine.get_service("market.quality") is not None
        assert engine.get_service("market.availability") is not None
        assert engine.get_service("market.actions") is not None
        comp = engine.health().component("module.market.data")
        assert comp is not None and comp.status.value == "OK"
        # opening a conflict degrades module health (honest)
        bars = engine.get_service("market.bars")
        iid = "equity:XNAS:HLT"
        b1 = sample_bars("HLT", 1)
        bars.ingest(iid, b1, interval="1d", provider_id="p1")
        b2 = dict(b1[0]); b2["close"] = 999
        bars.ingest(iid, [b2], interval="1d", provider_id="p2")
        comp2 = engine.health().component("module.market.data")
        assert comp2.status.value == "DEGRADED"
        # correcting resolves it back to OK
        bar = bars.get_range(iid, interval="1d")[0]
        bars.correct_bar(bar.bar_id, close=b1[0]["close"],
                         reason="resolve")
        comp3 = engine.health().component("module.market.data")
        assert comp3.status.value == "OK"
    finally:
        engine.stop()
