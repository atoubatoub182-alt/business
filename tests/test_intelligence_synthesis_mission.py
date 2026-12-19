"""Group F — synthesis preserving disagreements, missions, mission
control."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack  # noqa: E402

from omar_intelligence import (  # noqa: E402
    AgentRun,
    AgentRunStatus,
    MissionStatus,
)


def _run(agent: str, position: str | None, *,
         subject: str = "s1", status: AgentRunStatus =
         AgentRunStatus.OK, error: str = "",
         disagrees: list | None = None) -> AgentRun:
    output = None
    if position is not None:
        output = {"position": position, "confidence": 0.7,
                  "key_points": [], "risks": [],
                  "evidence_refs": [],
                  "disagrees_with": disagrees or []}
    return AgentRun(run_id=f"ar-{agent}", agent_id=agent,
                    status=status, subject_id=subject,
                    output=output, raw_text="raw",
                    error=error, started_at="t0",
                    finished_at="t1")


def test_synthesis_preserves_disagreements_verbatim(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "intelligence"))
    try:
        svc = engine.get_service("intelligence.service")
        runs = [
            _run("market_analyst", "constructive"),
            _run("fundamental_analyst", "constructive"),
            _run("risk_manager", "cautious", disagrees=[
                {"agent": "market_analyst",
                 "point": "quality score ignores gap risk"}]),
            _run("macro_analyst", None),           # unparsed
            _run("news_analyst", None,
                 status=AgentRunStatus.BLOCKED,
                 error="budget stopped: test"),
            _run("shariah_advisor", None,
                 status=AgentRunStatus.FAILED,
                 error="provider exploded"),
        ]
        synth = svc.synthesize(runs, subject_id="s1")
        # two distinct positions → disagreement, both sides listed
        assert synth.agreements == ()
        positions = {d["position"]: d["agents"]
                     for d in synth.disagreements}
        assert positions["constructive"] == [
            "fundamental_analyst", "market_analyst"]
        assert positions["cautious"] == ["risk_manager"]
        assert all(d["verbatim"] for d in synth.disagreements)
        # explicit annotation preserved
        assert synth.annotations == ({
            "from_agent": "risk_manager",
            "with_agent": "market_analyst",
            "point": "quality score ignores gap risk",
            "verbatim": True},)
        # every non-ok agent is listed, not hidden
        assert synth.unparsed_agents == ("macro_analyst",)
        assert synth.blocked_agents[0]["agent_id"] == "news_analyst"
        assert "budget stopped" in synth.blocked_agents[0]["reason"]
        assert synth.failed_agents[0]["agent_id"] == \
            "shariah_advisor"
        assert "not averaged" in synth.note
        d = synth.as_dict()
        assert d["method"] == "deterministic_merge"
    finally:
        engine.stop()


def test_synthesis_single_position_becomes_agreement(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "intelligence"))
    try:
        svc = engine.get_service("intelligence.service")
        runs = [_run("market_analyst", "neutral"),
                _run("risk_manager", "neutral"),
                _run("news_analyst", "neutral")]
        synth = svc.synthesize(runs, subject_id="s1")
        assert synth.agreements == ("neutral",)
        assert synth.disagreements == ()
        assert synth.parsed_agents == (
            "market_analyst", "news_analyst", "risk_manager")
        # one parsed agent alone cannot claim "agreement"
        solo = svc.synthesize([_run("market_analyst", "neutral")],
                              subject_id="s1")
        assert solo.agreements == ()
    finally:
        engine.stop()


def test_mission_blocked_without_ai_and_ok_with_mock(tmp_path):
    # without AI → mission BLOCKED, all runs blocked, persisted
    engine, _ = make_stack(tmp_path, ("data", "intelligence"))
    try:
        svc = engine.get_service("intelligence.service")
        mission = svc.run_mission("eq:XNAS:T", {"news": {}})
        assert mission.status is MissionStatus.BLOCKED
        assert len(mission.runs) == 8
        assert mission.synthesis is not None
        assert len(mission.synthesis.blocked_agents) == 8
        got = svc.get_mission(mission.mission_id)
        assert got and got["status"] == "blocked"
        assert got["synthesis"]["method"] == "deterministic_merge"
        with pytest.raises(KeyError):
            svc.run_mission("s", {}, agents=["ghost"])
    finally:
        engine.stop()

    # with AI (mock) → runs execute; responses unparsed but honest
    engine2, _ = make_stack(tmp_path, ("data", "ai", "intelligence"))
    try:
        svc2 = engine2.get_service("intelligence.service")
        mission2 = svc2.run_mission(
            "eq:XNAS:T",
            {"price_history": {"last_close": 100}},
            brief="full brief")
        assert mission2.status is MissionStatus.OK
        assert len(mission2.runs) == 8
        assert all(r.status is AgentRunStatus.OK
                   for r in mission2.runs)
        # mock answers don't satisfy the contract → recorded as
        # unparsed, never treated as positions
        assert set(mission2.synthesis.unparsed_agents) == {
            "fundamental_analyst", "macro_analyst",
            "market_analyst", "news_analyst",
            "risk_manager", "shariah_advisor",
            "strategy_analyst", "synthesis_editor"}
        assert mission2.synthesis.agreements == ()
        assert mission2.synthesis.disagreements == ()
        # subset of agents allowed
        mission3 = svc2.run_mission("eq:XNAS:T", {},
                                    agents=["risk_manager",
                                            "market_analyst"])
        assert len(mission3.runs) == 2
        assert mission3.status is MissionStatus.OK
    finally:
        engine2.stop()


def test_mission_control_status_observed_only(tmp_path):
    # without AI: inference unavailable + explicit note
    engine, _ = make_stack(tmp_path, ("data", "intelligence"))
    try:
        control = engine.get_service("intelligence.mission_control")
        st = control.status()
        assert st["agent_count"] == 8
        assert st["inference"]["available"] is False
        assert "BLOCKED" in st["inference"]["note"]
        assert st["budget"]["available"] is False
        assert any("cannot be bypassed" in n for n in st["notes"])
        assert st["run_totals"]["observed_cost_usd"] == 0.0
    finally:
        engine.stop()

    # with AI: budget snapshot visible, runs counted after missions
    engine2, _ = make_stack(tmp_path, ("data", "ai", "intelligence"))
    try:
        control2 = engine2.get_service("intelligence.mission_control")
        svc2 = engine2.get_service("intelligence.service")
        svc2.run_mission("s-mc", {"x": 1})
        st2 = control2.status()
        assert st2["inference"]["available"] is True
        assert "status" in st2["inference"]
        snap = st2["budget"]["snapshot"]
        assert isinstance(snap, dict) and snap
        assert st2["budget"]["stopped"] is False
        assert len(st2["recent_missions"]) == 1
        assert st2["recent_missions"][0]["agents_total"] == 8
        assert st2["recent_missions"][0]["agents_ok"] == 8
        assert st2["run_totals"]["by_status"].get("ok") == 8
        # observed cost never fabricated upward
        assert st2["run_totals"]["observed_cost_usd"] >= 0.0
    finally:
        engine2.stop()


def test_module_health_degrades_honestly(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "intelligence"))
    try:
        comp = engine.health().component(
            "module.intelligence.research")
        assert comp is not None
        assert comp.status.value == "DEGRADED"
        assert "BLOCK" in comp.message or "unavailable" in comp.message
    finally:
        engine.stop()

    engine2, _ = make_stack(tmp_path, ("data", "ai", "intelligence"))
    try:
        comp2 = engine2.health().component(
            "module.intelligence.research")
        assert comp2 is not None
        assert comp2.status.value == "OK"
        assert "inference=available" in comp2.message
        # budget stop → degraded again (visible control)
        budget = engine2.get_service("ai.budget")
        budget.emergency_stop("health test")
        comp3 = engine2.health().component(
            "module.intelligence.research")
        assert comp3.status.value == "DEGRADED"
        assert "STOPPED" in comp3.message
    finally:
        engine2.stop()
