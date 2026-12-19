"""IntelligenceService — run the eight specialists through
``ai.inference`` (the ONLY provider path; budget controls are
therefore non-bypassable) and merge their outputs with a synthesis
that preserves disagreements.

Offline behaviour is explicit: no AI module → BLOCKED; budget
stop → BLOCKED; provider failure → FAILED with the error kept.
No response is ever fabricated.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from .agents import AgentRegistry
from .store import IntelligenceStore
from .types import (
    AgentRun,
    AgentRunStatus,
    MissionReport,
    MissionStatus,
    Synthesis,
)

_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)


def _now_iso(now_fn: Callable[[], datetime]) -> str:
    return now_fn().isoformat(timespec="seconds")


def _digest(payload: Mapping[str, Any]) -> str:
    blob = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def parse_contract(text: str) -> dict[str, Any] | None:
    """Extract the agent output contract from a response; None when
    the response is not the contract JSON (never coerced)."""
    if not text:
        return None
    candidates: list[str] = []
    m = _JSON_FENCE.search(text)
    if m:
        candidates.append(m.group(1))
    stripped = text.strip()
    candidates.append(stripped)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if 0 <= start < end:
        candidates.append(stripped[start:end + 1])
    for c in candidates:
        try:
            obj = json.loads(c)
        except (TypeError, ValueError):
            continue
        if isinstance(obj, dict) and "position" in obj:
            return obj
    return None


class IntelligenceService:
    def __init__(self, store: IntelligenceStore, *,
                 registry: AgentRegistry | None = None,
                 inference: Any | None = None,
                 budget: Any | None = None,
                 now_fn: Callable[[], datetime] | None = None,
                 emit: Callable[[str, Mapping[str, Any]], None] | None
                 = None) -> None:
        self._store = store
        self._registry = registry or AgentRegistry()
        self._inference = inference
        self._budget = budget
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        self._emit = emit
        self._facts: Any | None = None
        self.link_errors: list[str] = []

    # -- wiring (module re-binds when context resolves AI later) ----------
    def bind(self, *, inference: Any | None = None,
             budget: Any | None = None,
             facts: Any | None = None) -> None:
        if inference is not None:
            self._inference = inference
        if budget is not None:
            self._budget = budget
        if facts is not None:
            self._facts = facts

    @property
    def registry(self) -> AgentRegistry:
        return self._registry

    # ------------------------------------------------------------------ run
    def run_agent(self, agent_id: str,
                  inputs: Mapping[str, Any], *,
                  subject_id: str = "",
                  brief: str = "") -> AgentRun:
        spec = self._registry.get(agent_id)          # KeyError if unknown
        started = _now_iso(self._now)
        digest = _digest({"agent": agent_id,
                          "subject": subject_id,
                          "inputs": dict(inputs), "brief": brief})
        base = dict(agent_id=agent_id, subject_id=subject_id,
                    inputs_digest=digest, started_at=started)

        def finish(status: AgentRunStatus, **kw: Any) -> AgentRun:
            run = AgentRun(
                run_id="ar-" + hashlib.sha256(
                    f"{agent_id}|{subject_id}|{started}|{digest}"
                    f"|{uuid.uuid4().hex}".encode()
                ).hexdigest()[:24],
                status=status, finished_at=_now_iso(self._now), **kw,
                **base)
            self._persist(run)
            if self._emit:
                try:
                    self._emit("intelligence.agent.run", {
                        "agent_id": agent_id,
                        "subject_id": subject_id,
                        "status": status.value})
                except Exception:             # noqa: BLE001
                    pass
            return run

        # -- honest preconditions (no AI, stopped budget) ---------------
        if self._inference is None:
            return finish(AgentRunStatus.BLOCKED,
                          error="ai.inference unavailable — AI "
                                "module not in stack (offline, no "
                                "fabricated output)")
        if self._budget is not None:
            try:
                if bool(self._budget.stopped):
                    return finish(
                        AgentRunStatus.BLOCKED,
                        error="budget stopped: "
                              f"{self._budget.stop_reason} "
                              "(non-bypassable)")
            except Exception:                 # noqa: BLE001
                pass

        # -- the single provider path: ai.inference.complete -------------
        from omar_ai import ChatRequest, Complexity, TaskType, \
            QualityTier
        from omar_ai.errors import BudgetError
        from omar_ai.redaction import scrub_text

        user_payload = scrub_text(json.dumps({
            "subject_id": subject_id,
            "brief": brief,
            "inputs": dict(inputs),
        }, indent=2, default=str))
        request = ChatRequest.of(
            user_payload,
            system=spec.system_prompt,
            task_type=TaskType(spec.task_type),
            quality_tier=QualityTier(spec.quality_tier),
            complexity=Complexity.MEDIUM,
            namespace="intelligence",
            metadata={"agent_id": agent_id,
                      "subject_id": subject_id},
        )
        try:
            result = self._inference.complete(request)
        except BudgetError as exc:
            return finish(AgentRunStatus.BLOCKED,
                          error=f"budget denied: {exc}")
        except Exception as exc:              # noqa: BLE001
            return finish(AgentRunStatus.FAILED,
                          error=f"{type(exc).__name__}: {exc}"[:500])
        parsed = parse_contract(result.text)
        cost = 0.0
        try:
            cost = float(result.cost.total_usd)  # type: ignore[attr-defined]
        except Exception:                     # noqa: BLE001
            try:
                cost = float(getattr(result.cost, "usd", 0.0) or 0.0)
            except Exception:                 # noqa: BLE001
                cost = 0.0
        return finish(
            AgentRunStatus.OK, output=parsed,
            raw_text=(result.text or "")[:4000],
            error="" if parsed else
                  "response did not satisfy the output contract "
                  "— kept verbatim, not coerced",
            provider_id=result.provider_id, model=result.model,
            cost_usd=cost, latency_ms=float(result.latency_ms),
            cached=bool(result.cached),
            correlation_id=result.correlation_id)

    def _persist(self, run: AgentRun) -> None:
        try:
            self._store.insert_run({
                "run_id": run.run_id, "agent_id": run.agent_id,
                "subject_id": run.subject_id,
                "status": run.status.value,
                "run_json": self._store.dumps(run.as_dict()),
                "cost_usd": run.cost_usd,
                "provider_id": run.provider_id,
                "started_at": run.started_at,
                "finished_at": run.finished_at,
                "created_at": run.started_at,
            })
        except Exception:                     # noqa: BLE001
            pass

    # ---------------------------------------------------------- synthesis
    def synthesize(self, runs: Sequence[AgentRun], *,
                   subject_id: str = "") -> Synthesis:
        """Deterministic merge. Disagreements are grouped and kept
        verbatim — never averaged into a fake consensus."""
        now = _now_iso(self._now)
        parsed = [r for r in runs
                  if r.status is AgentRunStatus.OK and r.output]
        unparsed = [r for r in runs
                    if r.status is AgentRunStatus.OK and not r.output]
        blocked = [r for r in runs
                   if r.status is AgentRunStatus.BLOCKED]
        failed = [r for r in runs
                  if r.status is AgentRunStatus.FAILED]

        positions: dict[str, str] = {}
        for r in parsed:
            pos = str((r.output or {}).get("position", "")).strip()
            if pos:
                positions[r.agent_id] = pos

        distinct = sorted(set(positions.values()))
        agreements: tuple[str, ...] = (
            (distinct[0],) if len(distinct) == 1 and len(positions) >= 2
            else ())
        disagreements: list[dict[str, Any]] = []
        if len(distinct) > 1:
            for pos in distinct:
                disagreements.append({
                    "position": pos,
                    "agents": sorted(
                        a for a, p in positions.items() if p == pos),
                    "verbatim": True,
                })
        annotations: list[dict[str, Any]] = []
        for r in parsed:
            for item in ((r.output or {}).get("disagrees_with") or []):
                if isinstance(item, dict):
                    annotations.append({
                        "from_agent": r.agent_id,
                        "with_agent": str(item.get("agent", "")),
                        "point": str(item.get("point", "")),
                        "verbatim": True,
                    })
        synth = Synthesis(
            subject_id=subject_id or (runs[0].subject_id if runs
                                      else ""),
            method="deterministic_merge",
            agreements=agreements,
            disagreements=tuple(disagreements),
            annotations=tuple(annotations),
            parsed_agents=tuple(sorted(positions)),
            unparsed_agents=tuple(sorted(
                r.agent_id for r in unparsed)),
            blocked_agents=tuple(
                {"agent_id": r.agent_id, "reason": r.error[:300]}
                for r in blocked),
            failed_agents=tuple(
                {"agent_id": r.agent_id, "reason": r.error[:300]}
                for r in failed),
            note=("disagreements preserved verbatim — not "
                  "averaged; blocked/failed agents are listed, "
                  "not hidden; unparsed responses kept as raw "
                  "text on their runs"),
            generated_at=now)
        try:
            self._store.insert_synthesis({
                "synthesis_id": "sy-" + hashlib.sha256(
                    f"{synth.subject_id}|{now}|"
                    f"{uuid.uuid4().hex}".encode()
                ).hexdigest()[:24],
                "subject_id": synth.subject_id,
                "synthesis_json": self._store.dumps(synth.as_dict()),
                "generated_at": now, "created_at": now,
            })
        except Exception:                     # noqa: BLE001
            pass
        return synth

    # ------------------------------------------------------------- mission
    def run_mission(self, subject_id: str,
                    inputs: Mapping[str, Any], *,
                    brief: str = "",
                    agents: Sequence[str] | None = None
                    ) -> MissionReport:
        """Run the fleet (default: all eight) + synthesis."""
        started = _now_iso(self._now)
        ids = list(agents) if agents else self._registry.ids()
        unknown = [a for a in ids if a not in self._registry]
        if unknown:
            raise KeyError(f"unknown agents: {unknown}")
        runs: list[AgentRun] = []
        for agent_id in ids:
            runs.append(self.run_agent(agent_id, inputs,
                                       subject_id=subject_id,
                                       brief=brief))
        synthesis = self.synthesize(runs, subject_id=subject_id)
        ok_count = sum(1 for r in runs
                       if r.status is AgentRunStatus.OK)
        if ok_count == len(runs):
            status = MissionStatus.OK
        elif ok_count:
            status = MissionStatus.PARTIAL
        else:
            status = MissionStatus.BLOCKED
        finished = _now_iso(self._now)
        mission = MissionReport(
            mission_id="ms-" + hashlib.sha256(
                f"{subject_id}|{started}|"
                f"{uuid.uuid4().hex}".encode()).hexdigest()[:24],
            subject_id=subject_id, status=status,
            runs=tuple(runs), synthesis=synthesis,
            started_at=started, finished_at=finished)
        self._store.insert_mission({
            "mission_id": mission.mission_id,
            "subject_id": subject_id,
            "status": status.value,
            "mission_json": self._store.dumps(mission.as_dict()),
            "started_at": started, "finished_at": finished,
            "created_at": started,
        })
        # memory integration (optional; failures recorded, never
        # silently dropped)
        if self._facts is not None:
            try:
                self._facts.record(
                    subject_id, "intelligence.mission_status",
                    status.value,
                    metadata={"mission_id": mission.mission_id,
                              "agents_ok": ok_count,
                              "agents_total": len(runs)})
            except Exception as exc:          # noqa: BLE001
                if len(self.link_errors) < 20:
                    self.link_errors.append(
                        f"facts: {type(exc).__name__}: {exc}"[:300])
        if self._emit:
            try:
                self._emit("intelligence.mission.completed", {
                    "mission_id": mission.mission_id,
                    "subject_id": subject_id,
                    "status": status.value})
            except Exception:                 # noqa: BLE001
                pass
        return mission

    # -------------------------------------------------------------- query
    def get_mission(self, mission_id: str) -> dict[str, Any] | None:
        row = self._store.get_mission(mission_id)
        if row is None:
            return None
        return self._store.loads(row.get("mission_json"), {})

    def list_missions(self, *, subject_id: str = "",
                      limit: int = 50) -> list[dict[str, Any]]:
        rows = self._store.list_missions(subject_id=subject_id,
                                         limit=limit)
        return [self._store.loads(r.get("mission_json"), {})
                for r in rows]

    def list_runs(self, *, agent_id: str = "",
                  subject_id: str = "") -> list[dict[str, Any]]:
        rows = self._store.list_runs(agent_id=agent_id,
                                     subject_id=subject_id)
        return [self._store.loads(r.get("run_json"), {})
                for r in rows]
