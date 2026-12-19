"""Intelligence types — agent specs, runs, synthesis, missions."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Mapping


class AgentRunStatus(str, Enum):
    OK = "ok"
    BLOCKED = "blocked"      # budget stop / AI module absent / no provider
    FAILED = "failed"        # provider or parse-level failure


class MissionStatus(str, Enum):
    OK = "ok"                # every agent ran
    PARTIAL = "partial"      # some blocked/failed, at least one ok
    BLOCKED = "blocked"      # no agent could run (budget/offline)


@dataclass(frozen=True)
class AgentSpec:
    agent_id: str
    name: str
    role: str
    system_prompt: str
    task_type: str = "research"          # omar_ai TaskType value
    quality_tier: str = "standard"       # omar_ai QualityTier value
    input_sections: tuple[str, ...] = ()
    description: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentRun:
    run_id: str
    agent_id: str
    status: AgentRunStatus
    subject_id: str = ""
    output: dict[str, Any] | None = None     # parsed contract JSON
    raw_text: str = ""
    error: str = ""
    provider_id: str = ""
    model: str = ""
    cost_usd: float = 0.0
    latency_ms: float = 0.0
    cached: bool = False
    correlation_id: str = ""
    inputs_digest: str = ""
    started_at: str = ""
    finished_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d


@dataclass
class Synthesis:
    subject_id: str
    method: str                       # deterministic_merge
    agreements: tuple[str, ...] = ()
    disagreements: tuple[dict[str, Any], ...] = ()
    annotations: tuple[dict[str, Any], ...] = ()
    parsed_agents: tuple[str, ...] = ()
    unparsed_agents: tuple[str, ...] = ()
    blocked_agents: tuple[dict[str, str]] = ()
    failed_agents: tuple[dict[str, str]] = ()
    note: str = ""
    generated_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "subject_id": self.subject_id, "method": self.method,
            "agreements": list(self.agreements),
            "disagreements": [dict(d) for d in self.disagreements],
            "annotations": [dict(a) for a in self.annotations],
            "parsed_agents": list(self.parsed_agents),
            "unparsed_agents": list(self.unparsed_agents),
            "blocked_agents": [dict(b) for b in self.blocked_agents],
            "failed_agents": [dict(f) for f in self.failed_agents],
            "note": self.note, "generated_at": self.generated_at,
        }


@dataclass
class MissionReport:
    mission_id: str
    subject_id: str
    status: MissionStatus
    runs: tuple[AgentRun, ...] = ()
    synthesis: Synthesis | None = None
    started_at: str = ""
    finished_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "subject_id": self.subject_id,
            "status": self.status.value,
            "runs": [r.as_dict() for r in self.runs],
            "synthesis": (self.synthesis.as_dict()
                          if self.synthesis else None),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }
