"""Research types — screening criteria, research objects, runs,
reports."""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Mapping, Sequence


class CriterionStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    UNEVALUABLE = "unevaluable"


class GroupMatch(str, Enum):
    ALL = "ALL"      # AND
    ANY = "ANY"      # OR
    NOT = "NOT"      # negation of the single child


class RunStatus(str, Enum):
    OK = "ok"
    DEGRADED = "degraded"    # optional step failed, rest ran
    FAILED = "failed"        # required step failed


@dataclass(frozen=True)
class Criterion:
    """One leaf test: observed[field] <op> value."""
    id: str
    field: str
    op: str                     # eq ne gt gte lt lte in between is_true
    value: Any
    label: str = ""

    def describe(self) -> str:
        return (f"{self.label or self.id}: observed['{self.field}'] "
                f"{self.op} {self.value!r}")


@dataclass(frozen=True)
class CriterionGroup:
    match: GroupMatch
    children: tuple[Any, ...]   # Criterion | CriterionGroup
    label: str = ""


@dataclass
class CriterionResult:
    id: str
    status: CriterionStatus
    kind: str                   # criterion | group
    field: str = ""
    op: str = ""
    expected: Any = None
    observed: Any = None
    reason: str = ""
    label: str = ""
    children: tuple["CriterionResult", ...] = ()

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        d["children"] = [c.as_dict() for c in self.children]
        return d


@dataclass
class ScreenResult:
    screen_name: str
    subject_id: str
    status: CriterionStatus
    tree: CriterionResult
    evidence_refs: tuple[str, ...] = ()
    missing_inputs: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "screen_name": self.screen_name,
            "subject_id": self.subject_id,
            "status": self.status.value,
            "tree": self.tree.as_dict(),
            "evidence_refs": list(self.evidence_refs),
            "missing_inputs": list(self.missing_inputs),
        }


@dataclass
class StepResult:
    step_id: str
    status: str                 # ok | failed | unevaluable | skipped
    output: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    started_at: str = ""
    finished_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunResult:
    run_id: str
    workflow: str
    subject_id: str
    status: RunStatus
    steps: tuple[StepResult, ...] = ()
    started_at: str = ""
    finished_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "workflow": self.workflow,
            "subject_id": self.subject_id,
            "status": self.status.value,
            "steps": [s.as_dict() for s in self.steps],
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


@dataclass(frozen=True)
class SectionSpec:
    id: str
    title: str
    required: bool = True
    description: str = ""


@dataclass
class ResearchReport:
    report_id: str
    subject_id: str
    title: str
    sections: dict[str, Any]        # section_id -> content
    missing_required: tuple[str, ...] = ()
    rendered_md: str = ""
    created_at: str = ""
    run_id: str = ""
    evidence_refs: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.missing_required

    def as_dict(self) -> dict[str, Any]:
        return {
            "report_id": self.report_id, "subject_id": self.subject_id,
            "title": self.title, "sections": self.sections,
            "missing_required": list(self.missing_required),
            "complete": self.complete, "created_at": self.created_at,
            "run_id": self.run_id,
            "evidence_refs": list(self.evidence_refs),
        }
