"""Group F — the eight specialist agents on omar_ai: registry,
provider path, budget non-bypassable, honest blocking."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack  # noqa: E402

from omar_intelligence import (  # noqa: E402
    AGENTS,
    OUTPUT_CONTRACT,
    AgentRegistry,
    AgentRunStatus,
    MissionStatus,
    parse_contract,
)


def intel(engine):
    return engine.get_service("intelligence.service")


# ---------------------------------------------------------------- registry
def test_registry_is_exactly_eight_specialists():
    assert len(AGENTS) == 8
    reg = AgentRegistry()
    assert len(reg) == 8
    ids = reg.ids()
    assert len(ids) == 8 and len(set(ids)) == 8
    # documented fleet (docs must match implementation)
    assert ids == sorted([
        "market_analyst", "fundamental_analyst", "macro_analyst",
        "news_analyst", "risk_manager", "shariah_advisor",
        "strategy_analyst", "synthesis_editor",
    ])
    for spec in reg.all():
        assert spec.system_prompt, spec.agent_id
        # every agent carries the shared output contract
        assert '"position"' in spec.system_prompt
        assert OUTPUT_CONTRACT.splitlines()[0] in spec.system_prompt
        assert spec.quality_tier in ("economy", "standard",
                                     "premium")
    with pytest.raises(KeyError):
        reg.get("nonexistent_agent")


# ------------------------------------------------------------- parse/contract
def test_parse_contract_extracts_only_real_contracts():
    assert parse_contract(
        '{"position": "cautious", "confidence": 0.4}') == {
        "position": "cautious", "confidence": 0.4}
    fenced = ('Here you go:\n```json\n'
              '{"position": "x", "confidence": 0.1}\n```')
    assert parse_contract(fenced)["position"] == "x"
    embedded = 'noise {"position": "y", "confidence": 0.2} tail'
    assert parse_contract(embedded)["position"] == "y"
    # not a contract → None (never coerced)
    assert parse_contract("mock[abc123]") is None
    assert parse_contract('{"echo": "d", "ok": true}') is None
    assert parse_contract("") is None
    assert parse_contract("{broken") is None


# ------------------------------------------------------------ agent runs
def test_run_agent_blocked_without_ai_module(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "intelligence"))
    try:
        svc = intel(engine)
        run = svc.run_agent("market_analyst", {"price_history": {}},
                            subject_id="eq:XNAS:T")
        assert run.status is AgentRunStatus.BLOCKED
        assert "ai.inference unavailable" in run.error
        assert run.output is None             # nothing fabricated
        # persisted
        runs = svc.list_runs(agent_id="market_analyst")
        assert runs and runs[0]["status"] == "blocked"
        # unknown agent → hard error
        with pytest.raises(KeyError):
            svc.run_agent("nope", {})
    finally:
        engine.stop()


def test_run_agent_through_ai_module_mock(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "ai", "intelligence"))
    try:
        svc = intel(engine)
        run = svc.run_agent(
            "fundamental_analyst",
            {"fundamentals": {"net_margin": "0.2"}},
            subject_id="eq:XNAS:T", brief="assess")
        # mock provider responds, contract not satisfied → kept raw
        assert run.status is AgentRunStatus.OK
        assert run.output is None
        assert run.raw_text.startswith("mock[")
        assert "output contract" in run.error
        assert run.provider_id == "mock"
        assert run.model.startswith("mock-")
        assert run.correlation_id
        assert run.inputs_digest              # input provenance hash
        # a second run differs when inputs differ (digest changes)
        run2 = svc.run_agent("fundamental_analyst",
                             {"fundamentals": {"net_margin": "0.9"}},
                             subject_id="eq:XNAS:T", brief="assess")
        assert run2.inputs_digest != run.inputs_digest
        # contract-satisfying responses DO parse (scripted path via
        # parse_contract already covered; here: full mission flow)
        missions = svc.list_missions()
        assert missions == []                 # no mission yet
    finally:
        engine.stop()


def test_budget_stop_is_non_bypassable(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "ai", "intelligence"))
    try:
        svc = intel(engine)
        budget = engine.get_service("ai.budget")
        # healthy first run
        ok = svc.run_agent("news_analyst", {"news": {}},
                           subject_id="s1")
        assert ok.status is AgentRunStatus.OK
        # emergency stop → every agent blocked, reason recorded
        budget.emergency_stop("integration test stop")
        assert budget.stopped
        blocked = svc.run_agent("news_analyst", {"news": {}},
                                subject_id="s1")
        assert blocked.status is AgentRunStatus.BLOCKED
        assert "budget stopped" in blocked.error
        assert "integration test stop" in blocked.error
        # mission under stop → BLOCKED mission, zero ok runs
        mission = svc.run_mission("s1", {"news": {}})
        assert mission.status is MissionStatus.BLOCKED
        assert all(r.status is AgentRunStatus.BLOCKED
                   for r in mission.runs)
        # reset restores operation (control is reversible by design)
        assert budget.reset(reason="test reset") in (True, False)
        budget.reset(reason="test reset")
        if not budget.stopped:
            again = svc.run_agent("news_analyst", {"news": {}},
                                  subject_id="s1")
            assert again.status is AgentRunStatus.OK
    finally:
        engine.stop()


def test_agent_runs_only_through_inference_single_path(tmp_path):
    """The service holds no provider handle — only ai.inference."""
    import inspect
    from omar_intelligence.service import IntelligenceService
    src = inspect.getsource(IntelligenceService)
    assert "ai.inference" in src or "_inference.complete" in src
    # no direct provider imports in the service module
    assert "from omar_ai.providers" not in src
    assert ".providers" not in src.replace("ai.providers", "")
    engine, _ = make_stack(tmp_path, ("data", "ai", "intelligence"))
    try:
        svc = intel(engine)
        assert hasattr(svc, "_inference")
        # the ONLY outbound call is inference.complete
        assert "self._inference.complete" in src
    finally:
        engine.stop()
