"""Analytical, operational and task-context memory."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import (
    AnalysisType,
    FactNotFoundError,
    ObservationKind,
)


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestAnalyses:
    def test_record_analysis(self, env):
        _, mod, ids = env
        a, created = mod.analyses.create(
            AnalysisType.VALUATION, "DCF base case",
            subject_ids=(ids["apple"],),
            methodology_version="dcf-v2",
            assumptions=("growth=5%", "wacc=8%"),
            outputs={"fair_value": "220"},
            evaluated_at=ts(-2000),
            reproducibility={"inputs": ["FY2025 statements"],
                             "steps": 4})
        assert created is True
        assert a.analysis_id.startswith("ana-")

    def test_analysis_search_by_subject(self, env):
        _, mod, ids = env
        mod.analyses.create(AnalysisType.RISK, "beta study",
                            subject_ids=(ids["apple"],))
        mod.analyses.create(AnalysisType.RISK, "other",
                            subject_ids=(ids["wire"],))
        rows = mod.analyses.search(subject_id=ids["apple"])
        assert len(rows) == 1

    def test_analysis_get_missing(self, env):
        _, mod, ids = env
        with pytest.raises(FactNotFoundError):
            mod.analyses.get("ana-" + "0" * 32)

    def test_analysis_is_not_a_fact(self, env):
        """Old analyses never appear as current facts."""
        _, mod, ids = env
        mod.analyses.create(AnalysisType.VALUATION, "old view",
                            subject_ids=(ids["apple"],),
                            outputs={"target": "100"},
                            evaluated_at=ts(-100000))
        facts = mod.facts.search(subject_id=ids["apple"])
        assert facts == []

    def test_revise_limitations(self, env):
        _, mod, ids = env
        a, _ = mod.analyses.create(AnalysisType.BACKTEST, "strat",
                                   subject_ids=(ids["apple"],))
        a2 = mod.analyses.revise_limitations(
            a.analysis_id, "overfit on 2020-2021 window")
        assert "overfit" in a2.limitations
        assert a2.version == a.version + 1

    def test_analysis_verification_default_unverified(self, env):
        _, mod, ids = env
        a, _ = mod.analyses.create(AnalysisType.ECONOMIC_RESEARCH,
                                   "rates view")
        assert a.verification_state == "unverified"


class TestObservations:
    def test_record_observation(self, env):
        _, mod, ids = env
        o, created = mod.observations.record(
            ObservationKind.PROVIDER_AVAILABILITY, "provider:mock",
            "availability", "operational", observed_at=ts(-10))
        assert created is True
        assert o.observation_id.startswith("obs-")

    def test_secret_redacted_on_write(self, env):
        _, mod, ids = env
        o, _ = mod.observations.record(
            ObservationKind.DIAGNOSTIC, "http", "error",
            "401 unauthorized Bearer "
            "eyJhbGciOiJIUzI1NiJ9SECRET",
            observed_at=ts(-10))
        assert "eyJhbGciOiJIUzI1NiJ9SECRET" not in (o.value or "")
        assert "REDACTED" in (o.value or "")

    def test_search_by_kind(self, env):
        _, mod, ids = env
        mod.observations.record(ObservationKind.ACQUISITION_FAILURE,
                                "provider:x", "error", "timeout")
        mod.observations.record(ObservationKind.WORKFLOW_RESULT,
                                "task:y", "result", "ok")
        rows = mod.observations.search(
            kind="acquisition_failure")
        assert len(rows) == 1

    def test_observation_not_a_fact(self, env):
        _, mod, ids = env
        mod.observations.record(ObservationKind.DIAGNOSTIC,
                                "provider:mock", "latency", "12ms")
        assert mod.facts.search() == []


class TestTaskContext:
    def test_open_and_get(self, env):
        _, mod, ids = env
        ctx, created = mod.task_context.open(
            "ws-research", "analyze AAPL", entity_ids=[ids["apple"]])
        assert created is True
        got = mod.task_context.get(ctx.task_id, workspace="ws-research")
        assert got.objective == "analyze AAPL"

    def test_cross_workspace_access_refused(self, env):
        _, mod, ids = env
        ctx, _ = mod.task_context.open("ws-private", "secret goal")
        with pytest.raises(PermissionError,
                           match="cross-workspace"):
            mod.task_context.get(ctx.task_id, workspace="ws-other")

    def test_update_and_complete(self, env):
        _, mod, ids = env
        ctx, _ = mod.task_context.open("ws-a", "goal")
        ctx2 = mod.task_context.update(
            ctx.task_id, workspace="ws-a",
            intermediate={"draft": "v1"})
        assert ctx2.intermediate["draft"] == "v1"
        ctx3 = mod.task_context.complete_task(ctx.task_id,
                                              workspace="ws-a")
        assert ctx3.state == "completed"

    def test_preferences_redacted(self, env):
        _, mod, ids = env
        ctx, _ = mod.task_context.open(
            "ws-a", "goal",
            preferences={"api_key": "api_key=abcdef1234567890"})
        assert "abcdef1234567890" not in str(ctx.preferences)

    def test_list_scoped_by_workspace(self, env):
        _, mod, ids = env
        mod.task_context.open("ws-a", "one")
        mod.task_context.open("ws-b", "two")
        assert len(mod.task_context.list(workspace="ws-a")) == 1

    def test_task_context_never_becomes_durable(self, env):
        _, mod, ids = env
        mod.task_context.open("ws-a", "remember revenue is 400B")
        assert mod.facts.search() == []
        assert mod.entities.search() != []  # only seeded entities
