"""Multi-model intelligence foundation: role assignments + guarded
collaboration.

Roles (research / reasoning / coding / validation / classification)
map to concrete (provider, model) pairs via configuration. **No role is
assigned by default** — availability is never claimed for models that
were not wired. Collaboration runs under hard guards: step limits,
token ceilings and duplicate-output detection prevent unbounded loops
and uncontrolled consumption.
"""

from __future__ import annotations

import hashlib
import threading
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Mapping

from .errors import PipelineLoopError, RoleNotAssignedError, RoutingError
from .types import (
    AIResult,
    ChatRequest,
    Complexity,
    Message,
    QualityTier,
    TaskType,
)


class ModelRole(str, Enum):
    RESEARCH = "research"
    REASONING = "reasoning"
    CODING = "coding"
    VALIDATION = "validation"
    CLASSIFICATION = "classification"


@dataclass(frozen=True)
class RoleAssignment:
    role: ModelRole
    provider_id: str
    model: str

    @property
    def target(self) -> str:
        return f"{self.provider_id}/{self.model}"


@dataclass
class PipelineBudget:
    """Hard ceilings for one orchestrated run."""

    max_steps: int = 6
    max_total_tokens: int = 20_000
    max_same_output_repeats: int = 1

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "PipelineBudget":
        return cls(
            max_steps=int(cfg.get("max_steps", 6)),
            max_total_tokens=int(cfg.get("max_total_tokens", 20_000)),
            max_same_output_repeats=int(
                cfg.get("max_same_output_repeats", 1)
            ),
        )


@dataclass(frozen=True)
class StepOutcome:
    role: ModelRole
    result: AIResult
    step: int
    tokens_used: int


@dataclass(frozen=True)
class ValidationOutcome:
    """Cross-model verification result (explicit about ignorance)."""

    checked: bool
    agree: bool | None          # None = could not verify (unassigned/etc.)
    notes: str
    validator: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "agree": self.agree,
            "notes": self.notes,
            "validator": self.validator,
        }


class CollaborationOrchestrator:
    """Runs role-assigned steps with loop/consumption guards."""

    def __init__(
        self,
        *,
        assignments: Mapping[ModelRole, RoleAssignment] | None = None,
        budget: PipelineBudget | None = None,
        infer: Callable[[ChatRequest], AIResult] | None = None,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._assignments: dict[ModelRole, RoleAssignment] = dict(
            assignments or {}
        )
        self.budget = budget or PipelineBudget()
        self._infer = infer
        self._emit = emit
        self._lock = threading.RLock()
        self._run_state: dict[str, Any] = {}

    # -- assignments -----------------------------------------------------
    def assign(
        self, role: ModelRole, provider_id: str, model: str
    ) -> None:
        with self._lock:
            self._assignments[role] = RoleAssignment(
                role=role, provider_id=provider_id, model=model
            )

    def assignment(self, role: ModelRole) -> RoleAssignment | None:
        with self._lock:
            return self._assignments.get(role)

    def assigned_roles(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(r.value for r in self._assignments))

    def is_assigned(self, role: ModelRole) -> bool:
        return self.assignment(role) is not None

    # -- guarded execution ------------------------------------------------
    def _new_run(self, run_id: str) -> dict[str, Any]:
        state = {
            "steps": 0,
            "tokens": 0,
            "output_hashes": [],   # list of (hash, count)
        }
        with self._lock:
            self._run_state[run_id] = state
        return state

    def _state(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._run_state.get(run_id)
        if state is None:
            state = self._new_run(run_id)
        return state

    def run_step(
        self,
        *,
        run_id: str,
        role: ModelRole,
        request: ChatRequest,
    ) -> StepOutcome:
        """Execute one role step (requires an assigned model)."""
        if self._infer is None:
            raise RoutingError(
                "orchestrator has no inference function wired",
                context={"role": role.value},
            )
        assignment = self.assignment(role)
        if assignment is None:
            raise RoleNotAssignedError(
                f"role {role.value!r} has no assigned model — "
                "assign one via config before using this role",
                context={
                    "role": role.value,
                    "assigned_roles": list(self.assigned_roles()),
                },
            )
        state = self._state(run_id)
        if state["steps"] >= self.budget.max_steps:
            raise PipelineLoopError(
                f"pipeline step limit reached ({self.budget.max_steps})",
                context={"run_id": run_id, "steps": state["steps"]},
            )
        # Explicit model selection through the normal request path.
        stamped = ChatRequest(
            messages=request.messages,
            correlation_id=request.correlation_id,
            task_type=request.task_type,
            complexity=request.complexity,
            quality_tier=request.quality_tier,
            model=assignment.model,
            provider=assignment.provider_id,
            params=request.params,
            json_schema=request.json_schema,
            stream=False,
            timeout_seconds=request.timeout_seconds,
            require_fresh=request.require_fresh,
            namespace=request.namespace,
            metadata={
                **dict(request.metadata),
                "pipeline_run": run_id,
                "pipeline_role": role.value,
            },
            cancel_token=request.cancel_token,
        )
        result = self._infer(stamped)

        # Loop guard: identical output repeated?
        digest = hashlib.sha256(result.text.encode()).hexdigest()[:16]
        outputs = state["output_hashes"]
        repeats = sum(1 for h, _c in outputs if h == digest)
        if repeats >= self.budget.max_same_output_repeats:
            if self._emit:
                self._emit(
                    "ai.pipeline.loop_blocked",
                    {"run_id": run_id, "role": role.value,
                     "repeats": repeats + 1},
                )
            raise PipelineLoopError(
                "duplicate model output detected — pipeline loop blocked",
                context={"run_id": run_id, "role": role.value,
                         "output_hash": digest},
            )
        for i, (h, c) in enumerate(outputs):
            if h == digest:
                outputs[i] = (h, c + 1)
                break
        else:
            outputs.append((digest, 1))

        state["steps"] += 1
        state["tokens"] += result.usage.total_tokens
        if state["tokens"] > self.budget.max_total_tokens:
            raise PipelineLoopError(
                "pipeline token budget exceeded — run stopped",
                context={
                    "run_id": run_id,
                    "tokens": state["tokens"],
                    "limit": self.budget.max_total_tokens,
                },
            )
        if self._emit:
            self._emit(
                "ai.pipeline.step",
                {
                    "run_id": run_id,
                    "role": role.value,
                    "step": state["steps"],
                    "tokens": state["tokens"],
                },
            )
        return StepOutcome(
            role=role,
            result=result,
            step=state["steps"],
            tokens_used=result.usage.total_tokens,
        )

    def cross_validate(
        self,
        *,
        run_id: str,
        producer_result: AIResult,
        claim: str,
        schema: Mapping[str, Any] | None = None,
    ) -> ValidationOutcome:
        """Have the VALIDATION role review a producer's claim.

        If no validation model is assigned, returns an *explicit*
        ``agree=None`` outcome — never pretends verification happened.
        """
        assignment = self.assignment(ModelRole.VALIDATION)
        if assignment is None:
            if self._emit:
                self._emit(
                    "ai.pipeline.validation_skipped",
                    {"run_id": run_id, "reason": "role unassigned"},
                )
            return ValidationOutcome(
                checked=False,
                agree=None,
                notes=(
                    "validation model not assigned — no cross-check "
                    "performed; treat the claim as unverified"
                ),
            )
        request = ChatRequest(
            messages=(
                Message.system(
                    "You are a strict validator. Compare the CLAIM against "
                    "the PRODUCER OUTPUT. Respond with JSON: "
                    '{"agree": true|false, "notes": "<short>"}'
                ),
                Message.user(
                    f"CLAIM:\n{claim}\n\nPRODUCER OUTPUT:\n"
                    f"{producer_result.text[:4000]}"
                ),
            ),
            task_type=TaskType.VALIDATE,
            complexity=Complexity.MEDIUM,
            quality_tier=QualityTier.PREMIUM,
            model=assignment.model,
            provider=assignment.provider_id,
            json_schema=schema or _VALIDATION_SCHEMA,
            namespace=f"pipeline:{run_id}",
            metadata={"pipeline_run": run_id, "pipeline_role": "validation"},
        )
        result = self._infer(request)
        data = result.structured or {}
        agree = data.get("agree")
        notes = str(data.get("notes") or "")
        return ValidationOutcome(
            checked=True,
            agree=bool(agree) if isinstance(agree, bool) else None,
            notes=notes or "validator returned no notes",
            validator=assignment.target,
        )

    def finish_run(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._run_state.pop(run_id, None) or {}
        if self._emit:
            self._emit("ai.pipeline.finished", {"run_id": run_id, **{
                k: v for k, v in state.items() if k != "output_hashes"
            }})
        return {
            "steps": state.get("steps", 0),
            "tokens": state.get("tokens", 0),
        }


_VALIDATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "agree": {"type": "boolean"},
        "notes": {"type": "string"},
    },
    "required": ["agree", "notes"],
    "additionalProperties": False,
}


__all__ = [
    "CollaborationOrchestrator",
    "ModelRole",
    "PipelineBudget",
    "RoleAssignment",
    "StepOutcome",
    "ValidationOutcome",
]
