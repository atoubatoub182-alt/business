"""Analytical + operational memory.

* ``AnalysisRepository`` — previous analyses as reproducible records
  (never promoted to current facts).
* ``ObservationRepository`` — operational knowledge (provider
  availability, workflow results) with secret redaction on write.
* ``TaskContextRepository`` — short-lived, workspace-scoped task
  context kept strictly separate from durable knowledge.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from omar_evidence.security import redact_secrets

from .errors import EventNotFoundError, FactNotFoundError
from .models import (
    KnowledgeAnalysis,
    KnowledgeEvidenceRef,
    KnowledgeObservation,
    KnowledgeRevision,
    ChangeKind,
    TaskContext,
    utcnow_iso,
)
from .store import MemoryStore, MAX_PAGE
from .types import AnalysisType, KnowledgeStatus, ObservationKind


class AnalysisRepository:
    """Historical analytical conclusions with reproducibility metadata."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda t, p: None)

    def record(self, analysis: KnowledgeAnalysis
               ) -> tuple[KnowledgeAnalysis, bool]:
        stored, created = self._store.put_analysis(analysis)
        if created:
            self._emit("memory.fact_recorded", {
                "schema": "memory.v1",
                "object_type": "analysis",
                "analysis_id": stored.analysis_id,
                "analysis_type": stored.analysis_type.value,
                "verification_state": stored.verification_state,
            })
        return stored, created

    def create(
        self,
        analysis_type: AnalysisType | str,
        title: str,
        **kwargs: Any,
    ) -> tuple[KnowledgeAnalysis, bool]:
        ana = KnowledgeAnalysis.create(analysis_type, title, **kwargs)
        return self.record(ana)

    def get(self, analysis_id: str) -> KnowledgeAnalysis:
        ana = self._store.get_analysis(analysis_id)
        if ana is None:
            raise FactNotFoundError(
                f"analysis not found: {analysis_id}",
                context={"analysis_id": analysis_id})
        return ana

    def try_get(self, analysis_id: str) -> KnowledgeAnalysis | None:
        return self._store.get_analysis(analysis_id)

    def search(self, *, analysis_type: str | None = None,
               subject_id: str | None = None, limit: int = 50,
               offset: int = 0) -> list[KnowledgeAnalysis]:
        return self._store.list_analyses(
            analysis_type=analysis_type, subject_id=subject_id,
            limit=min(int(limit), MAX_PAGE), offset=int(offset))

    def revise_limitations(self, analysis_id: str, limitations: str,
                           *, actor: str = "system"
                           ) -> KnowledgeAnalysis:
        ana = self.get(analysis_id)
        self._store.add_revision(KnowledgeRevision.create(
            "analysis", analysis_id, ana.version,
            ChangeKind.INTERPRETATION, ana.as_dict(),
            changed_fields=("limitations",), actor=actor))
        import dataclasses
        stored, _ = self._store.put_analysis(dataclasses.replace(
            ana, limitations=str(limitations)[:4096],
            version=ana.version + 1))
        return stored

    def count(self) -> int:
        return self._store.counts().get("memory_analyses", 0)


class ObservationRepository:
    """Operational memory — never stores secrets (redacted on write)."""

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda t, p: None)

    def record(
        self,
        kind: ObservationKind | str,
        subject: str,
        metric: str,
        value: Any = None,
        **kwargs: Any,
    ) -> tuple[KnowledgeObservation, bool]:
        if value is not None:
            value = redact_secrets(str(value))
        if "metadata" in kwargs and kwargs["metadata"]:
            kwargs["metadata"] = _redact_mapping(
                dict(kwargs["metadata"]))
        obs = KnowledgeObservation.create(kind, subject, metric, value,
                                          **kwargs)
        stored, created = self._store.put_observation(obs)
        return stored, created

    def get(self, observation_id: str) -> KnowledgeObservation:
        obs = self._store.get_observation(observation_id)
        if obs is None:
            raise EventNotFoundError(
                f"observation not found: {observation_id}")
        return obs

    def search(self, *, kind: str | None = None,
               subject: str | None = None,
               limit: int = 50) -> list[KnowledgeObservation]:
        return self._store.list_observations(
            kind=kind, subject=subject, limit=min(int(limit), MAX_PAGE))

    def count(self) -> int:
        return self._store.counts().get("memory_observations", 0)


class TaskContextRepository:
    """Workspace-scoped task context — isolated from shared knowledge.

    Cross-workspace access is refused (``workspace`` is mandatory on
    every read); content is never promoted to durable knowledge by
    this repository alone (learning admission decides that).
    """

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda t, p: None)

    def open(self, workspace: str, objective: str, *,
             task_id: str | None = None,
             entity_ids: Sequence[str] = (),
             preferences: Mapping[str, Any] | None = None,
             expires_at: str | None = None
             ) -> tuple[TaskContext, bool]:
        ctx = TaskContext.create(
            workspace, objective, task_id=task_id,
            entity_ids=tuple(entity_ids),
            preferences=(redact_mapping(dict(preferences))
                         if preferences else None),
            expires_at=expires_at)
        stored, created = self._store.put_task_context(ctx)
        if created:
            self._emit("memory.entity_created", {
                "schema": "memory.v1", "object_type": "task_context",
                "task_id": stored.task_id,
                "workspace": stored.workspace,
            })
        return stored, created

    def get(self, task_id: str, *, workspace: str) -> TaskContext:
        ctx = self._store.get_task_context(task_id)
        if ctx is None:
            raise EventNotFoundError(
                f"task context not found: {task_id}")
        if ctx.workspace != workspace:
            raise PermissionError(
                "cross-workspace task context access refused",
                {"task_id": task_id, "workspace": workspace})
        return ctx

    def update(self, task_id: str, *, workspace: str,
               preferences: Mapping[str, Any] | None = None,
               intermediate: Mapping[str, Any] | None = None,
               entity_ids: Sequence[str] | None = None,
               state: str | None = None) -> TaskContext:
        ctx = self.get(task_id, workspace=workspace)
        changes: dict[str, Any] = {"updated_at": utcnow_iso()}
        if preferences is not None:
            merged = dict(ctx.preferences)
            merged.update(redact_mapping(dict(preferences)))
            changes["preferences"] = merged
        if intermediate is not None:
            merged_i = dict(ctx.intermediate)
            merged_i.update(redact_mapping(dict(intermediate)))
            changes["intermediate"] = merged_i
        if entity_ids is not None:
            changes["entity_ids"] = tuple(entity_ids)
        if state is not None:
            changes["state"] = str(state)
        import dataclasses
        updated = dataclasses.replace(ctx, **changes)
        stored, _ = self._store.put_task_context(updated)
        return stored

    def list(self, *, workspace: str, state: str | None = None
             ) -> list[TaskContext]:
        return self._store.list_task_contexts(
            workspace=workspace, state=state)

    def complete_task(self, task_id: str, *,
                      workspace: str) -> TaskContext:
        """Mark a task context completed (retention cleans it up)."""
        return self.update(task_id, workspace=workspace,
                           state="completed")


def _redact_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in data.items():
        if isinstance(v, str):
            out[k] = redact_secrets(v)
        elif isinstance(v, Mapping):
            out[k] = _redact_mapping(v)
        else:
            out[k] = v
    return out


redact_mapping = _redact_mapping
