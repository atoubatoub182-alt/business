#!/usr/bin/env python3
"""Offline example: the 8 specialist agents (mock provider, budget
enforced), disagreement-preserving synthesis, advanced features and
mission control.

Run from the repo root:
    python3 examples/04_agents_features_mission.py
"""

from __future__ import annotations

from _harness import ExampleStack, banner, bars


def main() -> int:
    with ExampleStack("data", "evidence", "memory", "finance",
                      "market", "news", "analysis", "research",
                      "ai", "intelligence") as eng:
        banner("fleet")
        registry = eng.get_service("intelligence.agents")
        print(f"  agents ({len(registry)}): "
              + ", ".join(registry.ids()))
        assert len(registry) == 8

        banner("prepare subject")
        fin = eng.get_service("finance.instruments")
        inst, _ = fin.register("NVDA", "equity", exchange="XNAS",
                               name="Nvidia Corporation",
                               country="US")
        mkt = eng.get_service("market.bars")
        mkt.ingest(inst.instrument_id, bars("NVDA", 30),
                   interval="1d", provider_id="p1")

        banner("run a mission through ai.inference (mock provider)")
        intel = eng.get_service("intelligence.service")
        mission = intel.run_mission(
            inst.instrument_id,
            {"price_history": {"last_close": "100.5"},
             "screening": {"note": "no ratios supplied"}},
            brief="offline example brief")
        print(f"  mission {mission.mission_id} "
              f"status={mission.status.value}")
        ok = sum(1 for r in mission.runs
                 if r.status.value == "ok")
        print(f"  runs ok={ok}/{len(mission.runs)}; "
              f"provider={mission.runs[0].provider_id}")
        print(f"  unparsed responses kept verbatim: "
              f"{len(mission.synthesis.unparsed_agents)} agents "
              f"(mock text is not a contract — never coerced)")

        banner("budget stop is non-bypassable")
        budget = eng.get_service("ai.budget")
        budget.emergency_stop("example stop")
        blocked = intel.run_agent("risk_manager", {"risk": {}},
                                  subject_id=inst.instrument_id)
        print(f"  after emergency_stop → {blocked.status.value}: "
              f"{blocked.error[:80]}")
        assert blocked.status.value == "blocked"
        budget.reset(reason="example resume")

        banner("advanced features")
        feats = eng.get_service("intelligence.features")
        availability = feats.available()
        ready = sorted(k for k, v in availability.items()
                       if v["ready"])
        print(f"  ready features: {', '.join(ready)}")
        xray = feats.xray(inst.instrument_id)
        print(f"  x-ray facts: "
              + ", ".join(f["fact"] for f in xray["facts"]))
        trap = feats.trap(inst.instrument_id)
        print(f"  traps detected: {trap['trap_count']}")
        tm = feats.timemachine(inst.instrument_id,
                               "2025-01-10T00:00:00+00:00")
        print(f"  time-machine @2025-01-10: "
              f"{tm['bars_available']} bars, "
              f"no_lookahead={tm['no_lookahead']}")
        assert tm["no_lookahead"] is True

        banner("mission control (observed state only)")
        control = eng.get_service("intelligence.mission_control")
        st = control.status(recent=3)
        print(f"  agents={st['agent_count']} "
              f"inference_available={st['inference']['available']} "
              f"budget_stopped={st['budget']['stopped']}")
        print(f"  recent missions: "
              f"{[(m['status'], m['agents_ok']) for m in st['recent_missions']]}")
        print(f"  notes: {st['notes'][0][:70]}...")

        banner("health rollup")
        comp = eng.health().component(
            "module.intelligence.research")
        print(f"  intelligence: {comp.status.value} — "
              f"{comp.message}")

    banner("example complete — no network, no fabrication, "
           "budget enforced")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
