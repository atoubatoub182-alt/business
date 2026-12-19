"""omar_intelligence — Group F: specialist AI agents on omar_ai.

Eight agents, non-bypassable budget (via ai.inference only),
synthesis that preserves disagreements, mission control.
"""

from __future__ import annotations

from .agents import AGENTS, OUTPUT_CONTRACT, AgentRegistry
from .features import FEATURE_IDS, FeatureService
from .mission_control import MissionControlService
from .module import IntelligenceModule
from .service import IntelligenceService, parse_contract
from .store import IntelligenceStore
from .types import (
    AgentRun,
    AgentRunStatus,
    AgentSpec,
    MissionReport,
    MissionStatus,
    Synthesis,
)

__all__ = [
    "IntelligenceModule",
    "IntelligenceService", "MissionControlService",
    "AgentRegistry", "AGENTS", "OUTPUT_CONTRACT",
    "FeatureService", "FEATURE_IDS",
    "IntelligenceStore",
    "AgentSpec", "AgentRun", "AgentRunStatus",
    "MissionReport", "MissionStatus", "Synthesis",
    "parse_contract",
]
