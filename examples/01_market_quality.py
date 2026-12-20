#!/usr/bin/env python3
"""Offline example: market data ingestion, conflicts, quality and
availability — never fabricating a number.

Run from the repo root:  python3 examples/01_market_quality.py
"""

from __future__ import annotations

from _harness import ExampleStack, banner, bars


def main() -> int:
    with ExampleStack("data", "finance", "market") as engine:
        banner("register instrument")
        fin = engine.get_service("finance.instruments")
        inst, created = fin.register(
            "NVDA", "equity", exchange="XNAS",
            name="Nvidia Corporation", country="US")
        print(f"registered={created} id={inst.instrument_id}")

        banner("ingest bars + a deliberate provider conflict")
        market_bars = engine.get_service("market.bars")
        batch = bars("NVDA", 30)
        rep1 = market_bars.ingest(inst.instrument_id, batch,
                                  interval="1d", provider_id="p1")
        print(f"first ingest: inserted={rep1.inserted}")
        conflicting = dict(batch[-1])
        conflicting["close"] = round(conflicting["close"] + 5, 4)
        rep2 = market_bars.ingest(inst.instrument_id, [conflicting],
                                  interval="1d", provider_id="p2")
        print(f"second ingest: conflicts={rep2.conflicts} "
              f"(existing value KEPT, divergence recorded)")
        open_cf = market_bars.open_conflicts(inst.instrument_id)
        print(f"open conflicts: {len(open_cf)} → "
              f"{open_cf[0]['existing_value']} vs "
              f"{open_cf[0]['incoming_value']}")

        banner("quality report (measurable dimensions)")
        quality = engine.get_service("market.quality")
        rep = quality.assess(
            inst.instrument_id, interval="1d",
            start="2025-01-01T00:00:00+00:00",
            end="2025-01-31T23:59:59+00:00")
        for name, score in rep.as_dict()["scores"].items():
            print(f"  {name}: {score}")
        print(f"  notes: {len(rep.notes)} honest caveat(s)")

        banner("availability status (explicit, never invented)")
        avail = engine.get_service("market.availability")
        st = avail.status(inst.instrument_id)
        print(f"  status={st.status.value} detail={st.detail}")
        # a conflict makes availability CONFLICTING, not 'available'
        assert st.status.value == "conflicting"

        banner("as-of query (no look-ahead)")
        cut = batch[14]["ts"]
        asof = market_bars.as_of(inst.instrument_id, cut)
        print(f"  bars at or before {cut[:10]}: {len(asof)} "
              f"(later data excluded by construction)")
        assert all(b.ts <= cut for b in asof)

    banner("example complete — all data above was ingested, "
           "never fabricated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
