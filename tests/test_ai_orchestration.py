"""Multi-model foundation: role assignment, collaboration steps, loop
guards, consumption guards, cross-model validation."""

from __future__ import annotations

import pytest

from omar_ai import (
    ChatRequest,
    CollaborationOrchestrator,
    ModelRole,
    PipelineBudget,
    RoleAssignment,
    TaskType,
)
from omar_ai.errors import PipelineLoopError, RoleNotAssignedError
from omar_ai.types import AIResult, RouteDecision, Usage, UsageSource
from omar_ai.types import CostEstimate, QualityTier
from tests.ai_utils import general, inference, make_engine


def fake_result(text: str, tokens: int = 10) -> AIResult:
    return AIResult(
        text=text,
        provider_id="p",
        model="m",
        route=RouteDecision(
            provider_id="p", model="m",
            quality_tier=QualityTier.STANDARD, reason="test",
        ),
        usage=Usage(tokens // 2, tokens // 2, source=UsageSource.ESTIMATED),
        cost=CostEstimate(usd=0.0, priced=True,
                          usage=Usage(tokens // 2, tokens // 2),
                          price_card_known=True),
        latency_ms=1.0,
        cached=False,
        correlation_id="c",
    )


class TestRoleAssignment:
    def test_unassigned_role_refused(self):
        orch = CollaborationOrchestrator(infer=lambda r: fake_result("x"))
        with pytest.raises(RoleNotAssignedError):
            orch.run_step(
                run_id="r1",
                role=ModelRole.REASONING,
                request=general(),
            )

    def test_assignment_and_query(self):
        orch = CollaborationOrchestrator()
        orch.assign(ModelRole.CODING, "mock", "mock-standard")
        a = orch.assignment(ModelRole.CODING)
        assert a is not None
        assert a.target == "mock/mock-standard"
        assert orch.is_assigned(ModelRole.CODING) is True
        assert orch.is_assigned(ModelRole.RESEARCH) is False
        assert orch.assigned_roles() == ("coding",)

    def test_roles_not_claimed_by_default(self):
        orch = CollaborationOrchestrator()
        for role in ModelRole:
            assert orch.assignment(role) is None
            assert not orch.is_assigned(role)

    def test_missing_infer_is_typed_error(self):
        orch = CollaborationOrchestrator(
            assignments={
                ModelRole.VALIDATION: RoleAssignment(
                    ModelRole.VALIDATION, "mock", "mock-standard"
                )
            }
        )
        from omar_ai.errors import RoutingError

        with pytest.raises(RoutingError):
            orch.run_step(run_id="r", role=ModelRole.VALIDATION,
                          request=general())


class TestStepExecution:
    def make(self, text: str | None = None, **kw):
        seen: list[ChatRequest] = []
        counter = {"n": 0}

        def infer(request: ChatRequest) -> AIResult:
            seen.append(request)
            counter["n"] += 1
            # unique text by default so only explicit duplicate tests
            # trip the loop guard
            return fake_result(
                text if text is not None else f"output-{counter['n']}"
            )

        orch = CollaborationOrchestrator(
            assignments={
                ModelRole.REASONING: RoleAssignment(
                    ModelRole.REASONING, "mock", "mock-premium"
                ),
            },
            infer=infer,
            **kw,
        )
        return orch, seen

    def test_step_runs_assigned_model(self):
        orch, seen = self.make()
        outcome = orch.run_step(
            run_id="r1",
            role=ModelRole.REASONING,
            request=general(),
        )
        assert outcome.step == 1
        assert outcome.result.text.startswith("output-")
        assert seen[-1].model == "mock-premium"
        assert seen[-1].provider == "mock"

    def test_step_metadata_marks_pipeline(self):
        orch, seen = self.make()
        orch.run_step(run_id="r1", role=ModelRole.REASONING,
                      request=general())
        assert seen[-1].metadata["pipeline_run"] == "r1"
        assert seen[-1].metadata["pipeline_role"] == "reasoning"

    def test_step_limit_enforced(self):
        orch, _ = self.make(
            budget=PipelineBudget(max_steps=3, max_total_tokens=10_000)
        )
        for i in range(3):
            orch.run_step(run_id="r", role=ModelRole.REASONING,
                          request=general())
        with pytest.raises(PipelineLoopError) as ei:
            orch.run_step(run_id="r", role=ModelRole.REASONING,
                          request=general())
        assert "step limit" in str(ei.value)

    def test_token_budget_enforced(self):
        orch, _ = self.make(
            budget=PipelineBudget(max_steps=100, max_total_tokens=5)
        )
        with pytest.raises(PipelineLoopError) as ei:
            for _ in range(5):
                orch.run_step(run_id="r", role=ModelRole.REASONING,
                              request=general())
        assert "token budget" in str(ei.value)

    def test_duplicate_output_loop_blocked(self):
        # handler returns identical text every step
        orch, _ = self.make(
            text="identical",
            budget=PipelineBudget(
                max_steps=10, max_total_tokens=10_000,
                max_same_output_repeats=1,
            ),
        )
        orch.run_step(run_id="r", role=ModelRole.REASONING,
                      request=general())
        with pytest.raises(PipelineLoopError) as ei:
            orch.run_step(run_id="r", role=ModelRole.REASONING,
                          request=general())
        assert "duplicate" in str(ei.value).lower()

    def test_runs_are_isolated(self):
        orch, _ = self.make(
            budget=PipelineBudget(max_steps=2, max_total_tokens=10_000)
        )
        orch.run_step(run_id="a", role=ModelRole.REASONING,
                      request=general())
        orch.run_step(run_id="b", role=ModelRole.REASONING,
                      request=general())
        # separate run ids have separate budgets
        orch.run_step(run_id="b", role=ModelRole.REASONING,
                      request=general())
        with pytest.raises(PipelineLoopError):
            orch.run_step(run_id="b", role=ModelRole.REASONING,
                          request=general())

    def test_finish_run_reports_usage(self):
        orch, _ = self.make(
            budget=PipelineBudget(max_steps=10, max_total_tokens=10_000)
        )
        orch.run_step(run_id="r", role=ModelRole.REASONING,
                      request=general())
        summary = orch.finish_run("r")
        assert summary["steps"] == 1
        assert summary["tokens"] > 0
        # state cleared
        assert orch.finish_run("r")["steps"] == 0

    def test_loop_events_emitted(self):
        events = []
        orch, _ = self.make(
            text="constant reply",
            emit=lambda t, p: events.append(t),
            budget=PipelineBudget(max_steps=10, max_total_tokens=10_000,
                                  max_same_output_repeats=1),
        )
        orch.run_step(run_id="r", role=ModelRole.REASONING,
                      request=general())
        with pytest.raises(PipelineLoopError):
            orch.run_step(run_id="r", role=ModelRole.REASONING,
                          request=general())
        assert "ai.pipeline.step" in events
        assert "ai.pipeline.loop_blocked" in events


class TestCrossValidation:
    def make(self, validator_text: str):
        import json as _json
        from dataclasses import replace as _replace

        def infer(request: ChatRequest) -> AIResult:
            if request.task_type is TaskType.VALIDATE:
                base = fake_result(validator_text)
                try:
                    data = _json.loads(validator_text)
                except ValueError:
                    data = None
                return _replace(
                    base,
                    structured=data if isinstance(data, dict) else None,
                )
            return fake_result("producer says yes")

        orch = CollaborationOrchestrator(
            assignments={
                ModelRole.VALIDATION: RoleAssignment(
                    ModelRole.VALIDATION, "mock", "mock-premium"
                ),
            },
            infer=infer,
        )
        return orch

    def test_validation_agreement(self):
        import json

        orch = self.make(json.dumps(
            {"agree": True, "notes": "checks out"}
        ))
        outcome = orch.cross_validate(
            run_id="r",
            producer_result=fake_result("yes"),
            claim="the answer is 42",
        )
        assert outcome.checked is True
        assert outcome.agree is True
        assert "checks out" in outcome.notes
        assert outcome.validator == "mock/mock-premium"

    def test_validation_disagreement(self):
        import json

        orch = self.make(json.dumps(
            {"agree": False, "notes": "contradicted by source"}
        ))
        outcome = orch.cross_validate(
            run_id="r",
            producer_result=fake_result("nope"),
            claim="x",
        )
        assert outcome.checked is True
        assert outcome.agree is False

    def test_unassigned_validation_explicitly_unverified(self):
        orch = CollaborationOrchestrator()  # no assignments
        outcome = orch.cross_validate(
            run_id="r",
            producer_result=fake_result("x"),
            claim="trust me",
        )
        assert outcome.checked is False
        assert outcome.agree is None          # never pretends
        assert "unverified" in outcome.notes

    def test_validation_skipped_event(self):
        events = []
        orch = CollaborationOrchestrator(
            emit=lambda t, p: events.append(t)
        )
        orch.cross_validate(run_id="r",
                            producer_result=fake_result("x"),
                            claim="c")
        assert "ai.pipeline.validation_skipped" in events


class TestOrchestrationThroughModule:
    def test_module_exposes_orchestrator_service(self):
        engine = make_engine()
        try:
            orch = engine.get_service("ai.orchestration")
            assert isinstance(orch, CollaborationOrchestrator)
            assert orch.assigned_roles() == ()  # nothing claimed
        finally:
            engine.stop()

    def test_config_roles_assign_models(self):
        cfg = {
            "providers": [
                {"id": "mock", "kind": "mock",
                 "models": ["mock-standard", "mock-premium"]},
            ],
            "model_tiers": {"mock-standard": "standard",
                            "mock-premium": "premium"},
            "roles": {
                "reasoning": "mock/mock-premium",
                "validation": "mock/mock-standard",
            },
        }
        engine = make_engine(cfg)
        try:
            orch = engine.get_service("ai.orchestration")
            assert orch.is_assigned(ModelRole.REASONING)
            assert orch.is_assigned(ModelRole.VALIDATION)
            assert not orch.is_assigned(ModelRole.CODING)
            # run a real step through the wired inference service
            orch._infer = inference(engine).complete
            outcome = orch.run_step(
                run_id="t1",
                role=ModelRole.REASONING,
                request=general("think hard"),
            )
            assert outcome.result.text
            assert outcome.result.model == "mock-premium"
        finally:
            engine.stop()

    def test_cross_validate_via_real_module(self):
        import json

        payload = json.dumps({"agree": True, "notes": "ok"})
        cfg = {
            "providers": [
                {"id": "mock", "kind": "mock",
                 "models": ["mock-standard"],
                 "scripted": [payload]},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "roles": {"validation": "mock/mock-standard"},
        }
        engine = make_engine(cfg)
        try:
            orch = engine.get_service("ai.orchestration")
            outcome = orch.cross_validate(
                run_id="t",
                producer_result=fake_result("claim text"),
                claim="some claim",
            )
            assert outcome.checked is True
            assert outcome.agree is True
        finally:
            engine.stop()
