"""Group J — advanced intelligence features: radar, ripple, x-ray,
trap, what-if, time-machine, mirror, stress."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack, sample_bars  # noqa: E402

from omar_intelligence import FEATURE_IDS, FeatureService  # noqa: E402


def features(engine) -> FeatureService:
    return engine.get_service("intelligence.features")


_NAMES = {"NVDA": "Nvidia Corporation", "AMD":
          "Advanced Micro Devices"}


def setup_subject(engine, symbol="NVDA", n_bars=40):
    """Register instrument + bars + near-dup news across sources."""
    fin = engine.get_service("finance.instruments")
    fin.register(symbol, "equity", exchange="XNAS",
                 name=_NAMES.get(symbol, f"{symbol} Inc"),
                 country="US")
    inst = fin.resolve(symbol, exchange="XNAS")
    bars = engine.get_service("market.bars")
    batch = sample_bars(symbol, n_bars)
    bars.ingest(inst.instrument_id, batch, interval="1d",
                provider_id="p1")
    return inst.instrument_id


def test_feature_registry_and_honest_unavailability(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "intelligence"))
    try:
        ft = features(engine)
        assert set(FEATURE_IDS) == {
            "radar", "ripple", "xray", "trap", "whatif",
            "timemachine", "mirror", "stress"}
        avail = ft.available()
        assert set(avail) == set(FEATURE_IDS)
        # no data/market/news services → every feature not ready
        assert all(not v["ready"] for v in avail.values())
        assert avail["radar"]["missing"]
        # running any feature degrades to unavailable, never crashes
        for f in FEATURE_IDS:
            kwargs: dict = {}
            if f in ("timemachine",):
                kwargs = {"subject_id": "s", "as_of":
                          "2026-01-01T00:00:00+00:00"}
            elif f in ("whatif",):
                kwargs = {"subject_id": "s", "base_assumptions": {}}
            elif f == "radar":
                kwargs = {"subject_ids": ["s"]}
            else:
                kwargs = {"subject_id": "s"}
            out = ft.run(f, **kwargs)
            if f == "xray":
                # xray always runs: it reports absent sources as
                # facts instead of failing
                assert out["status"] == "ok"
                assert any(fact["value"] == "unavailable"
                           for fact in out["facts"])
                continue
            assert out["status"] == "unavailable", f
            assert out["missing_services"]
            assert "guess" in out["note"]
        with pytest.raises(KeyError):
            ft.run("nope")
    finally:
        engine.stop()


def test_xray_breakdown_names_sources(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market",
                                      "news", "intelligence"))
    try:
        iid = setup_subject(engine)
        ft = features(engine)
        out = ft.xray(iid)
        assert out["status"] == "ok"
        by_fact = {f["fact"]: f for f in out["facts"]}
        assert by_fact["identity"]["source"] == "finance.instruments"
        assert by_fact["bar_count"]["value"] == 40
        assert by_fact["bar_count"]["source"] == "market.bars"
        assert "availability" in by_fact
        # unknown subject → explicit NOT REGISTERED, not silent
        ghost = ft.xray("equity:XNAS:GHOST")
        gf = {f["fact"]: f for f in ghost["facts"]}
        assert gf["identity"]["value"] == "NOT REGISTERED"
    finally:
        engine.stop()


def test_radar_trap_mirror_detect_real_signals(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market",
                                      "news", "research",
                                      "intelligence"))
    try:
        iid = setup_subject(engine, n_bars=10)
        bars = engine.get_service("market.bars")
        news = engine.get_service("news.intelligence")
        # create a genuine provider conflict
        changed = sample_bars("NVDA", 10)[-1]
        changed["close"] = changed["close"] + 7
        bars.ingest(iid, [changed], interval="1d", provider_id="p2")
        # news linked to the subject via entity extraction
        news.ingest([
            {"headline": "Nvidia shares plunge after hack report",
             "url": "https://w.com/hack1", "guid": "r1"},
            {"headline": "Nvidia shares plunge after hack report",
             "url": "https://mirror.com/hack1", "guid": "r2"},
        ], source_id="wire1")
        news.ingest([{"headline":
                     "Nvidia shares plunge after major hack "
                     "report", "url": "https://wire2.com/hack1",
                     "guid": "r3"}], source_id="wire2")

        ft = features(engine)

        # radar: conflict + news signals observed with evidence
        radar = ft.radar([iid], window_days=3650)
        assert radar["status"] == "ok"
        kinds = {s["signal"] for s in radar["signals"]}
        assert "open_conflict" in kinds
        conflict_sig = next(s for s in radar["signals"]
                            if s["signal"] == "open_conflict")
        assert conflict_sig["severity"] == "high"
        assert conflict_sig["existing_value"] is not None
        assert conflict_sig["incoming_value"] is not None
        news_sigs = [s for s in radar["signals"]
                     if s["signal"] == "news_event"]
        assert news_sigs, "entity-linked news signal expected"
        assert all(s["item_id"] for s in news_sigs)

        # trap: unresolved conflict + rumor/stale checks
        trap = ft.trap(iid)
        assert trap["status"] == "ok"
        trap_kinds = {t["trap"] for t in trap["traps"]}
        assert "unresolved_conflict" in trap_kinds
        assert "screen_unevaluable" in trap_kinds   # no ratios
        for t in trap["traps"]:
            assert t["why_misleading"] and t["evidence"] is not None

        # mirror: divergence preserved with resolution label
        mirror = ft.mirror(iid)
        assert mirror["status"] == "ok"
        aspects = {d["aspect"] for d in mirror["divergences"]}
        assert "bar_field" in aspects
        bar_div = next(d for d in mirror["divergences"]
                       if d["aspect"] == "bar_field")
        assert bar_div["resolution"] == "kept_existing_and_recorded"
        assert bar_div["source_a"]["value"] != \
            bar_div["source_b"]["value"]
        # cross-source story framing (near-dup, different URLs)
        assert "story_framing" in aspects
        framing = next(d for d in mirror["divergences"]
                       if d["aspect"] == "story_framing")
        assert len(framing["sources"]) >= 2
    finally:
        engine.stop()


def test_timemachine_has_no_lookahead(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market",
                                      "news", "intelligence"))
    try:
        iid = setup_subject(engine, n_bars=30)   # from 2025-01-01
        news = engine.get_service("news.intelligence")
        news.ingest([
            {"headline": "Early news item about Nvidia",
             "url": "https://w.com/early", "guid": "tm1",
             "published_at": "2025-01-05T00:00:00+00:00"},
            {"headline": "Later news item about Nvidia",
             "url": "https://w.com/late", "guid": "tm2",
             "published_at": "2025-06-01T00:00:00+00:00"},
        ], source_id="wire1")
        ft = features(engine)
        out = ft.timemachine(iid, "2025-01-10T00:00:00+00:00")
        assert out["status"] == "ok"
        assert out["no_lookahead"] is True
        # only the first 10 bars exist at as_of
        assert out["bars_available"] == 10
        assert out["last_close_at_or_before"]["ts"][:10] <= \
            "2025-01-10"
        heads = [h["headline"] for h in out["news_at_or_before"]]
        assert any("Early" in h for h in heads)
        assert not any("Later" in h for h in heads)
        # future as_of sees everything
        out2 = ft.timemachine(iid, "2026-12-31T00:00:00+00:00")
        assert out2["bars_available"] == 30
    finally:
        engine.stop()


def test_ripple_links_via_co_mention(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market",
                                      "news", "intelligence"))
    try:
        fin = engine.get_service("finance.instruments")
        fin.register("NVDA", "equity", exchange="XNAS",
                     name="Nvidia Corporation", country="US")
        fin.register("AMD", "equity", exchange="XNAS",
                     name="Advanced Micro Devices", country="US")
        iid = fin.resolve("NVDA", exchange="XNAS").instrument_id
        aid = fin.resolve("AMD", exchange="XNAS").instrument_id
        bars = engine.get_service("market.bars")
        bars.ingest(iid, sample_bars("NVDA", 30), interval="1d",
                    provider_id="p1")
        bars.ingest(aid, sample_bars("AMD", 30), interval="1d",
                    provider_id="p1")
        news = engine.get_service("news.intelligence")
        news.ingest([{"headline":
                     "Nvidia and Advanced Micro Devices both rally "
                     "on chip demand",
                     "url": "https://w.com/both", "guid": "rp1"}],
                    source_id="wire1")
        ft = features(engine)
        out = ft.ripple(iid)
        assert out["status"] == "ok"
        related = {r["subject_id"]: r for r in out["related"]}
        assert aid in related, "AMD should co-mention with NVDA"
        link = related[aid]["linkages"][0]
        assert link["linkage"] == "co_mention"
        assert link["evidence"].startswith("cluster")
        assert "causality is NOT asserted" in out["note"]
    finally:
        engine.stop()


def test_whatif_and_stress_recompute_verdicts(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market",
                                      "analysis", "research",
                                      "intelligence"))
    try:
        iid = setup_subject(engine, n_bars=5)
        ft = features(engine)
        base = {"wacc": "0.10", "fcf0": "100", "growth": "0.04",
                "years": 5,
                "terminal": {"method": "gordon", "growth": "0.02"},
                "net_debt": "100", "shares": "50"}
        # what-if: 3×3 grid, no fabricated baseline when missing
        wi = ft.whatif(iid, base)
        assert wi["status"] == "ok"
        assert len(wi["rows"]) == 9
        assert wi["errors"] == []
        assert wi["base_assumptions"]["wacc"] == "0.10"
        no_base = ft.whatif(iid, {})
        assert no_base["status"] == "unevaluable"
        assert "inventing" in no_base["note"]

        # stress: shariah flip under +10pp shock
        stress = ft.stress(
            iid, ratio_shock_pp=10.0, wacc_shock=0.02,
            base_assumptions=base,
            shariah_inputs={
                "debt_to_assets": 0.25,
                "interest_income_ratio": 0.01,
                "non_permissible_revenue_ratio": 0.02,
                "liquid_assets_ratio": 0.10,
            })
        assert stress["status"] == "ok"
        by_check = {r["check"]: r for r in stress["results"]}
        sh = by_check["shariah"]
        assert sh["base"] == "pass"
        assert sh["shocked"] == "fail"
        assert sh["flipped"] is True
        dcf = by_check["dcf"]
        assert float(dcf["delta"]) < 0      # higher wacc → lower value
        # without inputs → honest unevaluable, no shock applied
        stress2 = ft.stress(iid)
        sh2 = next(r for r in stress2["results"]
                   if r["check"] == "shariah")
        assert sh2["status"] == "unevaluable"
    finally:
        engine.stop()


def test_features_dispatch_and_module_wiring(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market",
                                      "news", "analysis", "research",
                                      "intelligence"))
    try:
        ft = features(engine)
        assert isinstance(ft, FeatureService)
        avail = ft.available()
        assert avail["xray"]["ready"]
        assert avail["radar"]["ready"]
        assert avail["whatif"]["ready"]
        comp = engine.health().component(
            "module.intelligence.research")
        assert comp is not None
    finally:
        engine.stop()
