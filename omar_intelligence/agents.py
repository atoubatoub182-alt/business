"""The eight specialist agents — built ON omar_ai (single provider
framework; every call flows through ``ai.inference`` so budget,
caching, routing and audit apply uniformly).

Output contract for every specialist (synthesis depends on it):
``{"position": str, "confidence": float, "key_points": [str],
     "risks": [str], "evidence_refs": [str],
     "disagrees_with": [{"agent": str, "point": str}]}``
"""

from __future__ import annotations

from typing import Any

from .types import AgentSpec

OUTPUT_CONTRACT = """\
Respond ONLY with a JSON object using exactly this contract:
{
  "position": "<one-line stance, e.g. 'constructive' | 'cautious' | 'bearish' | 'insufficient data'>",
  "confidence": <0.0-1.0>,
  "key_points": ["<point>", ...],
  "risks": ["<risk>", ...],
  "evidence_refs": ["<id or source>", ...],
  "disagrees_with": [{"agent": "<agent_id>", "point": "<what you dispute>"}]
}
If the inputs are insufficient, use position "insufficient data" and
list what is missing. Never invent numbers that are not in inputs."""

_COMMON = (
    "You are a specialist analyst inside an offline-first financial "
    "intelligence platform. Use ONLY the provided inputs; state "
    "insufficiency explicitly; keep disagreements visible."
)

AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec(
        agent_id="market_analyst",
        name="Market Analyst",
        role="price history, data quality, technicals",
        system_prompt=(
            _COMMON + "\nFocus: price action, availability/quality "
            "scores, gaps, conflicts, indicator warm-ups.\n"
            + OUTPUT_CONTRACT),
        task_type="research", quality_tier="standard",
        input_sections=("market_quality", "price_history",
                        "technicals"),
        description="Reads market data quality + technicals"),
    AgentSpec(
        agent_id="fundamental_analyst",
        name="Fundamental Analyst",
        role="fundamentals and valuation",
        system_prompt=(
            _COMMON + "\nFocus: explicit-formula metrics, missing "
            "inputs (unevaluable ≠ zero), DCF assumptions echoed "
            "verbatim.\n" + OUTPUT_CONTRACT),
        task_type="research", quality_tier="premium",
        input_sections=("fundamentals", "valuation"),
        description="Fundamentals + valuation with visible "
                    "assumptions"),
    AgentSpec(
        agent_id="macro_analyst",
        name="Macro Analyst",
        role="macro relationships",
        system_prompt=(
            _COMMON + "\nFocus: observed vs theoretical vs "
            "statistical vs hypothesis — never upgrade a class.\n"
            + OUTPUT_CONTRACT),
        task_type="research", quality_tier="standard",
        input_sections=("macro",),
        description="Classified macro relationships only"),
    AgentSpec(
        agent_id="news_analyst",
        name="News Analyst",
        role="news and events",
        system_prompt=(
            _COMMON + "\nFocus: clusters, event categories, "
            "confirmed-vs-rumor sourcing quality; absence of news "
            "is not 'no news'.\n" + OUTPUT_CONTRACT),
        task_type="research", quality_tier="standard",
        input_sections=("news",),
        description="Event intelligence with sourcing classes"),
    AgentSpec(
        agent_id="risk_manager",
        name="Risk Manager",
        role="risk synthesis",
        system_prompt=(
            _COMMON + "\nFocus: enumerate risks observable in the "
            "inputs (data conflicts, staleness, leverage, "
            "concentration, model limits). No trade advice.\n"
            + OUTPUT_CONTRACT),
        task_type="reason", quality_tier="standard",
        input_sections=("risk", "market_quality", "news"),
        description="Risk factors grounded in inputs"),
    AgentSpec(
        agent_id="shariah_advisor",
        name="Shariah Advisor",
        role="evidence-based Shariah screening",
        system_prompt=(
            _COMMON + "\nFocus: screen results are evidence-based; "
            "unevaluable inputs must stay unevaluable — never "
            "assume compliance.\n" + OUTPUT_CONTRACT),
        task_type="research", quality_tier="standard",
        input_sections=("screening",),
        description="Shariah screen interpretation, no fatwa"),
    AgentSpec(
        agent_id="strategy_analyst",
        name="Strategy Analyst",
        role="cross-cutting strategy view (analysis only)",
        system_prompt=(
            _COMMON + "\nFocus: synthesize cross-sectional signals "
            "into an analytical stance. You have NO execution "
            "capability and must not propose orders.\n"
            + OUTPUT_CONTRACT),
        task_type="reason", quality_tier="premium",
        input_sections=("price_history", "fundamentals", "macro",
                        "news"),
        description="Analytical stance only — never orders"),
    AgentSpec(
        agent_id="synthesis_editor",
        name="Synthesis Editor",
        role="final synthesis preserving disagreements",
        system_prompt=(
            _COMMON + "\nFocus: merge specialist positions into one "
            "brief. MUST copy every disagreement verbatim into "
            "disagreements; never average conflicting views into a "
            "fake consensus.\n" + OUTPUT_CONTRACT),
        task_type="summarize", quality_tier="standard",
        input_sections=(),
        description="Preserves disagreements verbatim"),
)

AGENT_INDEX: dict[str, AgentSpec] = {a.agent_id: a for a in AGENTS}


class AgentRegistry:
    def __init__(self, agents: tuple[AgentSpec, ...] = AGENTS) -> None:
        self._agents = dict((a.agent_id, a) for a in agents)

    def get(self, agent_id: str) -> AgentSpec:
        if agent_id not in self._agents:
            raise KeyError(f"unknown agent {agent_id!r}")
        return self._agents[agent_id]

    def all(self) -> list[AgentSpec]:
        return list(self._agents.values())

    def ids(self) -> list[str]:
        return sorted(self._agents)

    def __len__(self) -> int:
        return len(self._agents)

    def __contains__(self, agent_id: object) -> bool:
        return agent_id in self._agents
