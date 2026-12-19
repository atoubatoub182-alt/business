"""Mission control — fleet status, budget visibility, recent
missions. Reports observed state only (no synthetic uptime)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from .store import IntelligenceStore
from .types import AgentRunStatus


class MissionControlService:
    def __init__(self, store: IntelligenceStore, *,
                 service: Any | None = None,
                 inference: Any | None = None,
                 budget: Any | None = None,
                 now_fn: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._service = service
        self._inference = inference
        self._budget = budget
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    def bind(self, *, service: Any, inference: Any | None,
             budget: Any | None) -> None:
        self._service = service
        self._inference = inference
        self._budget = budget

    def status(self, *, recent: int = 10) -> dict[str, Any]:
        """One snapshot: agents, AI availability, budget state,
        recent mission outcomes — observed, never invented."""
        agents: list[dict[str, str]] = []
        if self._service is not None:
            for spec in self._service.registry.all():
                agents.append({
                    "agent_id": spec.agent_id, "name": spec.name,
                    "role": spec.role,
                    "quality_tier": spec.quality_tier,
                })
        inference_state: dict[str, Any] = {
            "available": self._inference is not None,
            "note": ("ai.inference resolved — provider path active"
                     if self._inference is not None else
                     "ai.inference NOT resolved — agent runs will "
                     "be BLOCKED (no fabrication)"),
        }
        if self._inference is not None:
            try:
                inference_state["status"] = self._inference.status()
            except Exception as exc:          # noqa: BLE001
                inference_state["status_error"] = (
                    f"{type(exc).__name__}: {exc}"[:200])
        budget_state: dict[str, Any] = {
            "available": self._budget is not None,
        }
        if self._budget is not None:
            try:
                budget_state.update(
                    {"snapshot": self._budget.snapshot(),
                     "stopped": bool(self._budget.stopped),
                     "stop_reason": self._budget.stop_reason})
            except Exception as exc:          # noqa: BLE001
                budget_state["snapshot_error"] = (
                    f"{type(exc).__name__}: {exc}"[:200])
        else:
            budget_state["note"] = ("ai.budget not resolved — no "
                                    "spend controls visible here")
        missions: list[dict[str, Any]] = []
        for row in self._store.list_missions(limit=recent):
            doc = self._store.loads(row.get("mission_json"), {}) or {}
            missions.append({
                "mission_id": doc.get("mission_id", ""),
                "subject_id": doc.get("subject_id", ""),
                "status": doc.get("status", ""),
                "started_at": doc.get("started_at", ""),
                "finished_at": doc.get("finished_at", ""),
                "agents_ok": sum(
                    1 for r in doc.get("runs", [])
                    if r.get("status") == AgentRunStatus.OK.value),
                "agents_total": len(doc.get("runs", [])),
            })
        runs = self._store.list_runs(limit=200)
        by_status: dict[str, int] = {}
        total_cost = 0.0
        for r in runs:
            st = str(r.get("status", ""))
            by_status[st] = by_status.get(st, 0) + 1
            total_cost += float(r.get("cost_usd") or 0.0)
        return {
            "generated_at": self._now().isoformat(timespec="seconds"),
            "agents": agents,
            "agent_count": len(agents),
            "inference": inference_state,
            "budget": budget_state,
            "recent_missions": missions,
            "run_totals": {"by_status": by_status,
                           "observed_cost_usd": round(total_cost, 6),
                           "note": "cost is what providers reported "
                                   "or were estimated at — never "
                                   "recomputed upward"},
            "notes": [
                "agent runs flow exclusively through ai.inference — "
                "budget/routing/cache/audit cannot be bypassed",
                "BLOCKED runs are first-class outcomes (budget stop "
                "or offline), never silent successes",
            ],
        }
