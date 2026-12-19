"""omar_research — Group E: research engine.

Composable screening (AND/OR/NOT, explainable), evidence-based
Shariah screen, research objects, orchestration, 14-section
report generation.
"""

from __future__ import annotations

from .module import ResearchModule
from .objects import ResearchObjectService
from .orchestrator import ResearchOrchestrator, StepSpec
from .reports import (
    REQUIRED_IDS,
    SECTION_SPECS,
    ReportError,
    ReportService,
)
from .screening import (
    SHARIAH_DEFAULT_THRESHOLDS,
    SHARIAH_SOURCE,
    Screen,
    ScreeningService,
    evaluate,
)
from .store import ResearchStore
from .types import (
    Criterion,
    CriterionGroup,
    CriterionResult,
    CriterionStatus,
    GroupMatch,
    ResearchReport,
    RunResult,
    RunStatus,
    ScreenResult,
    SectionSpec,
    StepResult,
)

__all__ = [
    "ResearchModule", "ResearchStore", "Screen",
    "ScreeningService", "ResearchObjectService",
    "ResearchOrchestrator", "StepSpec", "ReportService",
    "ReportError", "SECTION_SPECS", "REQUIRED_IDS",
    "Screen", "Criterion", "CriterionGroup", "CriterionResult",
    "CriterionStatus", "GroupMatch", "ScreenResult",
    "ResearchReport", "RunResult", "RunStatus", "StepResult",
    "SectionSpec", "evaluate",
    "SHARIAH_DEFAULT_THRESHOLDS", "SHARIAH_SOURCE",
]