"""Research orchestration — ordered workflows over Phase 2 services.

Failures are never hidden: a required step failure fails the run; an
optional step failure degrades it (and is recorded). Missing
services produce explicit UNEVALUABLE steps, not silent gaps.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from .store import ResearchStore
from .types import RunResult, RunStatus, StepResult

StepFn = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class StepSpec:
    step_id: str
    fn: StepFn
    required: bool = True


class ResearchOrchestrator:
    def __init__(self, store: ResearchStore, *,
                 context: Any = None,
                 now_fn: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._ctx = context
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        self._workflows: dict[str, tuple[StepSpec, ...]] = {}
        self._background: Any = None
        self._bg_handler_registered = False

    # -- background integration (optional; no second task framework) ----
    def bind_background(self, background: Any) -> None:
        """Attach ``background.engine`` facade only — the handler
        is registered lazily inside ``submit_workflow`` so a
        registration failure surfaces at admission time instead of
        being swallowed here."""
        if background is None:
            return
        self._background = background

    def _background_handler(self, payload: Mapping[str, Any],
                            context: Any = None) -> Any:
        workflow = str(payload.get("workflow", ""))
        subject_id = str(payload.get("subject_id", ""))
        initial = payload.get("initial") or {}
        run = self.run(workflow, subject_id, initial=initial)
        return run.as_dict()

    def submit_workflow(self, workflow: str, subject_id: str, *,
                        initial: Mapping[str, Any] | None = None
                        ) -> dict[str, Any]:
        """Enqueue a research workflow on the background engine.
        Raises when background is unavailable — never silently
        runs async-looking work inline."""
        if self._background is None:
            raise RuntimeError(
                "background engine not bound — async workflow "
                "submission unavailable")
        if workflow not in self._workflows:
            raise KeyError(f"unknown workflow {workflow!r}")
        # register the handler immediately before admission —
        # never swallow a registration failure
        if not self._bg_handler_registered:
            self._background.register_handler(
                "research.workflow", self._background_handler)
            self._bg_handler_registered = True
        result = self._background.submit("research.workflow", {
            "workflow": workflow, "subject_id": subject_id,
            "initial": dict(initial or {})})
        out: dict[str, Any] = {"workflow": workflow,
                               "subject_id": subject_id}
        if isinstance(result, dict):
            out.update(result)
        else:
            for attr in ("task_id", "admitted", "status", "reason"):
                if hasattr(result, attr):
                    out[attr] = getattr(result, attr)
        return out

    # -- registration -----------------------------------------------------
    def register_workflow(self, name: str,
                          steps: Sequence[StepSpec]) -> None:  # noqa: F821
        if not steps:
            raise ValueError("workflow needs at least one step")
        ids = [s.step_id for s in steps]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate step ids")
        self._workflows[name] = tuple(steps)

    def workflows(self) -> list[str]:
        return sorted(self._workflows)

    # -- execution ---------------------------------------------------------
    def run(self, workflow: str, subject_id: str, *,
            initial: Mapping[str, Any] | None = None) -> RunResult:
        if workflow not in self._workflows:
            raise KeyError(f"unknown workflow {workflow!r}")
        started = self._now().isoformat(timespec="seconds")
        state: dict[str, Any] = {
            "subject_id": subject_id,
            "steps": {},
            "services": self._service_index(),
        }
        if initial:
            state.update(dict(initial))
        step_results: list[StepResult] = []
        run_status = RunStatus.OK
        for spec in self._workflows[workflow]:
            t0 = self._now().isoformat(timespec="seconds")
            try:
                output = spec.fn(state) or {}
                status = str(output.pop("_status", "ok"))
                error = str(output.pop("_error", ""))
                if status == "unevaluable" and spec.required:
                    # unevaluable is an honest outcome, not a crash
                    status = "unevaluable"
            except Exception as exc:          # noqa: BLE001
                output = {}
                status = "failed"
                error = f"{type(exc).__name__}: {exc}"[:500]
            t1 = self._now().isoformat(timespec="seconds")
            res = StepResult(step_id=spec.step_id, status=status,
                             output=output, error=error,
                             started_at=t0, finished_at=t1)
            step_results.append(res)
            state["steps"][spec.step_id] = output
            if status == "failed":
                if spec.required:
                    run_status = RunStatus.FAILED
                    break
                run_status = RunStatus.DEGRADED
            elif status == "unevaluable" and run_status is RunStatus.OK:
                # recorded on the step; run continues but is noted
                run_status = RunStatus.DEGRADED
        finished = self._now().isoformat(timespec="seconds")
        run = RunResult(
            run_id="rr-" + hashlib.sha256(
                f"{workflow}|{subject_id}|{started}".encode()
            ).hexdigest()[:24],
            workflow=workflow, subject_id=subject_id,
            status=run_status, steps=tuple(step_results),
            started_at=started, finished_at=finished)
        self._store.insert_run({
            "run_id": run.run_id, "workflow": workflow,
            "subject_id": subject_id,
            "status": run_status.value,
            "run_json": self._store.dumps(run.as_dict()),
            "started_at": started, "finished_at": finished,
            "created_at": started,
        })
        return run

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._store.get_run(run_id)
        if row is None:
            return None
        return self._store.loads(row.get("run_json"), {})

    # -- default workflow ---------------------------------------------------
    def register_default_workflows(self) -> None:
        """``full_research``: identity → market quality → price
        history → technicals → news → valuation (needs
        assumptions) → screening inputs → report parts."""
        self.register_workflow("full_research", (
            StepSpec("identity", _step_identity, required=True),
            StepSpec("market_quality", _step_market_quality,
                     required=False),
            StepSpec("price_history", _step_price_history,
                     required=True),
            StepSpec("technicals", _step_technicals, required=False),
            StepSpec("news_events", _step_news, required=False),
            StepSpec("valuation_inputs", _step_valuation,
                     required=False),
            StepSpec("screening_inputs", _step_screening,
                     required=False),
        ))

    # -- helpers -------------------------------------------------------------
    def _service_index(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self._ctx is None:
            return out
        for name in ("finance.instruments", "market.bars",
                     "market.quality", "market.availability",
                     "analysis.technical", "analysis.valuation",
                     "analysis.fundamentals", "news.intelligence",
                     "research.screening"):
            svc = self._ctx.try_resolve(name)
            if svc is not None:
                out[name] = svc
        return out


# --------------------------------------------------------------- step impls
def _need(state: Mapping[str, Any], name: str) -> Any:
    svc = state["services"].get(name)
    if svc is None:
        raise RuntimeError(f"service '{name}' unavailable")
    return svc


def _unevaluable(reason: str) -> dict[str, Any]:
    return {"_status": "unevaluable", "_error": "",
            "reason": reason}


def _step_identity(state: dict[str, Any]) -> dict[str, Any]:
    svc = state["services"].get("finance.instruments")
    if svc is None:
        # identity is required context for research
        return {"_status": "unevaluable",
                "reason": "finance.instruments unavailable — "
                          "identity not verified"}
    inst = svc.get(state["subject_id"])
    if inst is None:
        raise RuntimeError(
            f"instrument {state['subject_id']} not registered")
    d = inst.as_dict()
    return {"instrument_id": d["instrument_id"],
            "symbol": d["symbol"], "name": d.get("name", ""),
            "asset_class": d["asset_class"],
            "exchange": d.get("exchange", ""),
            "status": d.get("status", "")}


def _step_market_quality(state: dict[str, Any]) -> dict[str, Any]:
    services = state["services"]
    iid = state["subject_id"]
    if "market.availability" in services:
        st = services["market.availability"].status(iid)
        out = {"availability": st.status.value,
               "detail": st.detail, "last_ts": st.last_ts,
               "bar_count": st.bar_count}
        if "market.quality" in services:
            rep = services["market.quality"].assess(
                iid, persist=False)
            out["quality_scores"] = rep.as_dict()["scores"]
            out["quality_notes"] = list(rep.notes)
        return out
    if "market.quality" in services:
        rep = services["market.quality"].assess(iid, persist=False)
        return {"quality_scores": rep.as_dict()["scores"],
                "quality_notes": list(rep.notes)}
    return _unevaluable("no market quality service available")


def _step_price_history(state: dict[str, Any]) -> dict[str, Any]:
    bars = _need(state, "market.bars")
    iid = state["subject_id"]
    latest = bars.latest(iid)
    pairs = bars.closes(iid, limit=120)
    closes = [c for _ts, c in pairs]
    if not closes:
        return {"_status": "unevaluable",
                "reason": "no price history stored for subject"}
    return {"latest": latest.as_dict() if latest else None,
            "close_count": len(closes),
            "first_close": closes[0],
            "last_close": closes[-1],
            "closes_tail": closes[-60:]}


def _step_technicals(state: dict[str, Any]) -> dict[str, Any]:
    tech = state["services"].get("analysis.technical")
    if tech is None:
        return _unevaluable("analysis.technical unavailable")
    closes = state["steps"].get("price_history", {}).get(
        "closes_tail")
    if not closes:
        return _unevaluable("no closes to analyze")
    sma = tech.sma(closes, min(20, max(2, len(closes) // 2)))
    rsi = tech.rsi(closes, min(14, max(2, len(closes) // 3)))
    defined_sma = [v for v in sma if v is not None]
    defined_rsi = [v for v in rsi if v is not None]
    return {"sma_last": str(defined_sma[-1]) if defined_sma else None,
            "rsi_last": str(defined_rsi[-1]) if defined_rsi else None,
            "points": len(closes),
            "warmup_note": "warm-up points excluded, never backfilled"}


def _step_news(state: dict[str, Any]) -> dict[str, Any]:
    news = state["services"].get("news.intelligence")
    if news is None:
        return _unevaluable("news.intelligence unavailable")
    iid = state["subject_id"]
    symbol = state["steps"].get("identity", {}).get("symbol", "")
    items = news.search(query=symbol, limit=10) if symbol else []
    return {"headline_count": len(items),
            "headlines": [{"headline": i["headline"],
                           "event_class": i["event_class"],
                           "published_at": i["published_at"]}
                          for i in items[:5]],
            "note": "observed headlines only — absence is not "
                    "'no news'"}


def _step_valuation(state: dict[str, Any]) -> dict[str, Any]:
    """Valuation requires explicit assumptions — without them the
    step is honestly unevaluable (never a made-up number)."""
    assumptions = state.get("valuation_assumptions")
    if not assumptions:
        return _unevaluable(
            "no valuation assumptions supplied — intrinsic value "
            "not computed (never fabricated)")
    val = _need(state, "analysis.valuation")
    res = val.dcf(state["subject_id"], assumptions)
    return {"dcf": res}


def _step_screening(state: dict[str, Any]) -> dict[str, Any]:
    screening = state["services"].get("research.screening")
    if screening is None:
        return _unevaluable("research.screening unavailable")
    inputs = state.get("screening_inputs")
    if inputs:
        res = screening.shariah(state["subject_id"], inputs=inputs)
        return {"shariah": res.as_dict()}
    # no inputs → unevaluable verdict (never assumed compliant)
    res = screening.shariah(state["subject_id"])
    return {"shariah": res.as_dict(),
            "note": "no ratio inputs supplied — unevaluable is the "
                    "only honest verdict"}
