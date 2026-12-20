"""Experiment framework — reproducible, traceable historical runs.

Every experiment records: strategy id+version (or template+params),
dataset snapshot, universe, time range, simulation/cost config,
random seed, software version, start/completion time, results,
warnings and status. Results are traceable to the exact config and
data that generated them (snapshot content hash + config hash).

Optional integration: memory facts (``experiment.published``) and
evidence provenance claims when those services are bound — link
failures are recorded, never swallowed.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Sequence

from omar_quant.errors import BoundsError, QuantError
from omar_quant.strategy import StrategySpec, make_template

from .store import ExperimentStore, loads

SOFTWARE_VERSION = "phase3-1.0"
MAX_EXPERIMENTS_PER_GROUP = 200


class ExperimentError(QuantError):
    pass


@dataclass
class ExperimentRecord:
    experiment_id: str
    name: str
    strategy_id: str
    strategy_version: str
    status: str
    created_at: str
    group_id: str = ""
    template: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    snapshot_id: str = ""
    universe: tuple[str, ...] = ()
    start: str = ""
    end: str = ""
    sim_config: dict[str, Any] = field(default_factory=dict)
    cost_model: dict[str, Any] = field(default_factory=dict)
    random_seed: int = 0
    software_version: str = SOFTWARE_VERSION
    started_at: str = ""
    completed_at: str = ""
    run_id: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: str = ""

    def config_hash(self) -> str:
        raw = ExperimentStore.dumps({
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "template": self.template, "params": self.params,
            "snapshot_id": self.snapshot_id,
            "universe": list(self.universe),
            "start": self.start, "end": self.end,
            "sim_config": self.sim_config,
            "cost_model": self.cost_model,
            "random_seed": self.random_seed,
            "software_version": self.software_version,
        })
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "name": self.name, "group_id": self.group_id,
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "template": self.template, "params": self.params,
            "snapshot_id": self.snapshot_id,
            "universe": list(self.universe),
            "start": self.start, "end": self.end,
            "sim_config": self.sim_config,
            "cost_model": self.cost_model,
            "random_seed": self.random_seed,
            "software_version": self.software_version,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "run_id": self.run_id,
            "result": self.result, "warnings": self.warnings,
            "error": self.error,
            "config_hash": self.config_hash(),
        }


class ExperimentService:
    """Create / run / cancel / compare / reproduce experiments."""

    def __init__(self, store: ExperimentStore, *, backtest: Any,
                 strategies: Any, snapshots: Any,
                 facts: Any = None, claims: Any = None) -> None:
        self._store = store
        self._backtest = backtest
        self._strategies = strategies
        self._snapshots = snapshots
        self._facts = facts
        self._claims = claims
        self._link_errors: list[str] = []
        self._cancel: set[str] = set()

    @property
    def link_errors(self) -> list[str]:
        return list(self._link_errors)

    # --------------------------------------------------------- create
    def create(self, *, name: str, strategy_id: str,
               strategy_version: str = "1",
               template: str = "", params: Mapping[str, Any] | None = None,
               universe: Sequence[str] = (), start: str = "",
               end: str = "", snapshot_id: str = "",
               sim_config: Mapping[str, Any] | None = None,
               cost_model: Mapping[str, Any] | None = None,
               group_id: str = "", random_seed: int = 0
               ) -> ExperimentRecord:
        if not name:
            raise ExperimentError("experiment name required")
        if not start or not end or start >= end:
            raise ExperimentError("start must precede end")
        group_exps = self._store.list(
            group_id=group_id) if group_id else []
        if len(group_exps) >= MAX_EXPERIMENTS_PER_GROUP:
            raise BoundsError(
                f"group {group_id!r} exceeds "
                f"{MAX_EXPERIMENTS_PER_GROUP} experiments")
        now = _now()
        rec = ExperimentRecord(
            experiment_id="exp-" + hashlib.sha256(
                f"{name}|{uuid.uuid4()}".encode()).hexdigest()[:14],
            name=name, strategy_id=strategy_id,
            strategy_version=strategy_version, status="created",
            created_at=now, group_id=group_id,
            template=template, params=dict(params or {}),
            snapshot_id=snapshot_id,
            universe=tuple(universe), start=start, end=end,
            sim_config=dict(sim_config or {}),
            cost_model=dict(cost_model or {}),
            random_seed=random_seed,
            software_version=SOFTWARE_VERSION)
        self._store.put({
            "namespace": "experiments",
            "experiment_id": rec.experiment_id,
            "name": name, "group_id": group_id,
            "strategy_id": strategy_id,
            "strategy_version": strategy_version,
            "template": template,
            "params_json": ExperimentStore.dumps(rec.params),
            "snapshot_id": snapshot_id,
            "universe_json": ExperimentStore.dumps(list(universe)),
            "start": start, "end": end,
            "sim_config_json": ExperimentStore.dumps(rec.sim_config),
            "cost_model_json": ExperimentStore.dumps(rec.cost_model),
            "random_seed": random_seed,
            "software_version": SOFTWARE_VERSION,
            "status": "created", "created_at": now,
            "warnings_json": "[]", "error": "",
            "version": 1,
        })
        return rec

    def get(self, experiment_id: str) -> ExperimentRecord | None:
        row = self._store.get(experiment_id)
        return self._to_rec(row) if row else None

    def list(self, **kw: Any) -> list[ExperimentRecord]:
        return [self._to_rec(r) for r in self._store.list(**kw)]

    # ----------------------------------------------------------- run
    def run(self, experiment_id: str) -> ExperimentRecord:
        rec = self.get(experiment_id)
        if rec is None:
            raise ExperimentError(
                f"experiment {experiment_id!r} not found")
        if rec.status == "cancelled":
            raise ExperimentError("cancelled experiment cannot be run")
        if rec.status == "running":
            raise ExperimentError(
                "experiment already running (single-runner rule)")
        if rec.status == "succeeded":
            return rec
        if experiment_id in self._cancel:
            self._cancel.discard(experiment_id)
            self._set(experiment_id, status="cancelled")
            rec.status = "cancelled"
            return rec
        self._set(experiment_id, status="running",
                  started_at=_now())
        rec.status = "running"
        try:
            spec = self._resolve_strategy(rec)
            from omar_backtest import BacktestConfig
            cfg = self._build_config(rec)
            bt_result = self._backtest.run(spec, cfg)
            if bt_result.status == "failed":
                raise ExperimentError("backtest reported failed status")
            rec.snapshot_id = bt_result.snapshot.get("snapshot_id", rec.snapshot_id)
            rec.result = {
                "run_id": bt_result.run_id,
                "status": bt_result.status,
                "metrics": bt_result.metrics,
                "equity_curve": [list(p) for p in
                                 bt_result.equity_curve],
                "trade_count": len(bt_result.trades),
                "warnings": bt_result.warnings,
                "snapshot": bt_result.snapshot,
                "config_hash": rec.config_hash(),
                "signal_counts": bt_result.signal_counts,
                "unevaluable_decisions":
                    bt_result.unevaluable_decisions,
            }
            rec.warnings = list(bt_result.warnings)
            rec.run_id = bt_result.run_id
            rec.status = "succeeded"
            self._set(experiment_id, status="succeeded",
                      completed_at=_now(),
                      run_id=rec.run_id,
                      snapshot_id=rec.snapshot_id,
                      result_json=ExperimentStore.dumps(rec.result),
                      warnings_json=ExperimentStore.dumps(
                          rec.warnings))
            self._publish(rec)
        except Exception as exc:
            rec.status = "failed"
            rec.error = f"{type(exc).__name__}: {exc}"
            self._set(experiment_id, status="failed",
                      completed_at=_now(), error=rec.error)
            raise ExperimentError(
                f"experiment failed: {rec.error}",
                context={"experiment_id": experiment_id}
            ) from exc
        return rec

    def cancel(self, experiment_id: str) -> str:
        """Cancel a created/running experiment (checked between
        steps for long groups)."""
        rec = self.get(experiment_id)
        if rec is None:
            raise ExperimentError(
                f"experiment {experiment_id!r} not found")
        if rec.status in ("succeeded", "failed", "cancelled"):
            return rec.status
        if rec.status == "running":
            self._cancel.add(experiment_id)
            return "cancellation_requested"
        self._set(experiment_id, status="cancelled")
        return "cancelled"

    # ---------------------------------------------------- reproduce
    def reproduce(self, experiment_id: str, *,
                  require_complete: bool = False) -> dict[str, Any]:
        """Compare observed replay inputs; optionally require a complete manifest.

        Current manifests are incomplete, so strict replay fails before
        starting another backtest rather than certifying reproducibility.
        """
        rec = self.get(experiment_id)
        if rec is None:
            raise ExperimentError(
                f"experiment {experiment_id!r} not found")
        if rec.status != "succeeded":
            raise ExperimentError(
                "only succeeded experiments can be reproduced")
        if require_complete:
            raise ExperimentError("full reproduction requires a complete input manifest; verification is not implemented")
        clone = self.create(
            name=f"{rec.name} [reproduce]",
            strategy_id=rec.strategy_id,
            strategy_version=rec.strategy_version,
            template=rec.template, params=rec.params,
            universe=rec.universe, start=rec.start, end=rec.end,
            snapshot_id=rec.snapshot_id,
            sim_config=rec.sim_config, cost_model=rec.cost_model,
            group_id=rec.group_id, random_seed=rec.random_seed)
        clone = self.run(clone.experiment_id)
        orig_curve = rec.result.get("equity_curve", [])
        new_curve = clone.result.get("equity_curve", [])
        old_manifest = rec.result.get("snapshot", {}).get("input_manifest", {})
        new_manifest = clone.result.get("snapshot", {}).get("input_manifest", {})
        manifest_match = bool(old_manifest.get("observed_input_hash")) and (
            old_manifest.get("observed_input_hash") == new_manifest.get("observed_input_hash"))
        identical = manifest_match and orig_curve == new_curve and \
            rec.config_hash() == clone.config_hash() and \
            rec.result.get("snapshot", {}).get("content_hash") == \
            clone.result.get("snapshot", {}).get("content_hash")
        return {
            "original": experiment_id,
            "reproduction": clone.experiment_id,
            "config_hash_match": rec.config_hash() ==
            clone.config_hash(),
            "equity_curve_identical": orig_curve == new_curve,
            "observed_inputs_match": manifest_match,
            "snapshot_hash_match": rec.result.get(
                "snapshot", {}).get("content_hash") ==
            clone.result.get("snapshot", {}).get("content_hash"),
            "identical": identical,
            "full_input_reproducibility_verified": False,
            "note": "Observed inputs and outputs compared; full input completeness and historical availability remain unverified.",
        }

    # ----------------------------------------------------- compare
    def compare(self, experiment_ids: Sequence[str]
                ) -> dict[str, Any]:
        """Compare experiments; config differences are EXPOSED."""
        if len(experiment_ids) < 2:
            raise ExperimentError("need ≥2 experiments to compare")
        recs: list[ExperimentRecord] = []
        for eid in experiment_ids:
            r = self.get(eid)
            if r is None:
                raise ExperimentError(f"experiment {eid!r} not found")
            if r.status != "succeeded":
                raise ExperimentError(
                    f"experiment {eid} status={r.status} — only "
                    "succeeded runs compare")
            recs.append(r)
        base = recs[0]
        diffs: list[dict[str, Any]] = []
        for other in recs[1:]:
            d: dict[str, Any] = {}
            for field_name in ("snapshot_id", "start", "end",
                               "sim_config", "cost_model",
                               "universe", "template"):
                a = getattr(base, field_name)
                b = getattr(other, field_name)
                if a != b:
                    d[field_name] = {"a": a, "b": b}
            if base.result.get("snapshot", {}).get("content_hash") \
                    != other.result.get("snapshot", {}).get(
                        "content_hash"):
                d["content_hash"] = "DIFFERENT DATA"
            if d:
                diffs.append({"pair": [base.experiment_id,
                                       other.experiment_id],
                              "differences": d})
        comparable = not diffs
        rows = []
        for r in recs:
            m = r.result.get("metrics", {})
            rows.append({
                "experiment_id": r.experiment_id,
                "name": r.name, "config_hash": r.config_hash(),
                "strategy_id": r.strategy_id,
                "params": r.params,
                "total_return": m.get("total_return", {}).get(
                    "value"),
                "sharpe": m.get("sharpe", {}).get("value"),
                "max_drawdown": m.get("max_drawdown", {}).get(
                    "value"),
                "trades": r.result.get("trade_count"),
            })
        return {
            "comparable": comparable,
            "reason": "" if comparable else
            "configuration/data differences found — metrics are "
            "NOT directly comparable",
            "differences": diffs,
            "rows": rows,
        }

    # -------------------------------------------------- snooping log
    def snooping_report(self, strategy_id: str) -> dict[str, Any]:
        """Data-snooping exposure: how much has been searched."""
        rows = self._store.list(strategy_id=strategy_id)
        params_seen = {ExperimentStore.dumps(
            loads(r.get("params_json", "{}"), {}))
            for r in rows}
        runs = len(rows)
        threshold = 30
        warnings = []
        if runs > threshold:
            warnings.append(
                f"{runs} experiments on {strategy_id!r} exceed the "
                f"snooping threshold ({threshold}) — reported "
                "performance is increasingly likely to be "
                "in-sample selection, not signal")
        return {
            "strategy_id": strategy_id,
            "experiment_count": runs,
            "distinct_param_sets": len(params_seen),
            "threshold": threshold,
            "warnings": warnings,
        }

    # ------------------------------------------------------ internals
    def _resolve_strategy(self, rec: ExperimentRecord
                          ) -> StrategySpec:
        if rec.template:
            if not rec.universe:
                raise ExperimentError(
                    "template experiments need a universe")
            return make_template(
                rec.template, strategy_id=rec.strategy_id,
                version=rec.strategy_version,
                universe=rec.universe, params=rec.params)
        spec = self._strategies.get(rec.strategy_id,
                                    rec.strategy_version or None)
        if spec is None:
            raise ExperimentError(
                f"strategy {rec.strategy_id!r} not found")
        if rec.params:
            # params on a stored strategy must map to sizing_params
            # (expression constants are build-time by design)
            spec = StrategySpec.from_dict({
                **spec.to_dict(),
                "sizing_params": {
                    **spec.sizing_params, **rec.params}})
        return spec

    def _build_config(self, rec: ExperimentRecord):
        from omar_backtest import BacktestConfig, ExecutionConfig
        if not isinstance(rec.sim_config.get("require_point_in_time", False), bool):
            raise ExperimentError("require_point_in_time must be a boolean")
        exec_cfg = ExecutionConfig.from_dict(
            {**rec.cost_model,
             **rec.sim_config.get("execution", {})})
        return BacktestConfig(
            instruments=tuple(rec.universe) or (),
            interval=str(rec.sim_config.get("interval", "1d")),
            start=rec.start, end=rec.end,
            initial_cash=Decimal(str(
                rec.sim_config.get("initial_cash", "100000"))),
            mode=str(rec.sim_config.get("mode", "portfolio")),
            snapshot_id=rec.snapshot_id,
            execution=exec_cfg,
            liquidate_at_end=bool(rec.sim_config.get(
                "liquidate_at_end", False)),
            risk_free=float(rec.sim_config.get("risk_free", 0.0)),
            benchmark_id=str(rec.sim_config.get("benchmark_id", "")),
            random_seed=rec.random_seed,
            require_point_in_time=rec.sim_config.get("require_point_in_time", False),
            corporate_action_method=rec.sim_config.get("corporate_action_method", "legacy_adjusted"),
            price_convention=rec.sim_config.get("price_convention", "undeclared"),
            max_bars=int(rec.sim_config.get("max_bars", 5000)))

    def _set(self, experiment_id: str, **changes: Any) -> None:
        self._store.update(experiment_id, changes)

    def _publish(self, rec: ExperimentRecord) -> None:
        """Evidence provenance claim + memory fact (optional).

        Link failures are recorded in ``link_errors`` — never
        swallowed, never blocking the experiment result itself.
        """
        claim_refs: list[str] = []
        if self._claims is not None:
            try:
                claim, _created = self._claims.create(
                    text=(f"Experiment {rec.experiment_id} "
                          f"produced run {rec.run_id} under config "
                          f"{rec.config_hash()} on snapshot "
                          f"{rec.snapshot_id}"),
                    category="provenance",
                    subject=rec.strategy_id,
                    predicate="research_result",
                    extraction={
                        "experiment_id": rec.experiment_id,
                        "run_id": rec.run_id,
                        "config_hash": rec.config_hash(),
                        "snapshot_id": rec.snapshot_id,
                        "total_return": rec.result.get(
                            "metrics", {}).get(
                                "total_return", {}).get("value"),
                    })
                claim_refs.append(claim.claim_id)
            except Exception as exc:
                self._link_errors.append(
                    f"evidence claim failed: "
                    f"{type(exc).__name__}: {exc}")
        if self._facts is not None:
            try:
                self._facts.record(
                    rec.strategy_id,
                    "experiment.published",
                    rec.experiment_id,
                    claim_refs=claim_refs,
                    metadata={"run_id": rec.run_id,
                              "config_hash": rec.config_hash(),
                              "snapshot_id": rec.snapshot_id})
            except Exception as exc:
                self._link_errors.append(
                    f"memory fact failed: {type(exc).__name__}: "
                    f"{exc}")

    @staticmethod
    def _to_rec(row: Mapping[str, Any]) -> ExperimentRecord:
        return ExperimentRecord(
            experiment_id=str(row["experiment_id"]),
            name=str(row.get("name", "")),
            strategy_id=str(row.get("strategy_id", "")),
            strategy_version=str(row.get("strategy_version", "")),
            status=str(row.get("status", "created")),
            created_at=str(row.get("created_at", "")),
            group_id=str(row.get("group_id", "")),
            template=str(row.get("template", "")),
            params=loads(row.get("params_json", "{}"), {}),
            snapshot_id=str(row.get("snapshot_id", "")),
            universe=tuple(loads(row.get("universe_json", ""),
                                 [])),
            start=str(row.get("start", "")),
            end=str(row.get("end", "")),
            sim_config=loads(row.get("sim_config_json", "{}"), {}),
            cost_model=loads(row.get("cost_model_json", "{}"), {}),
            random_seed=int(row.get("random_seed", 0)),
            software_version=str(row.get("software_version", "")),
            started_at=str(row.get("started_at", "")),
            completed_at=str(row.get("completed_at", "")),
            run_id=str(row.get("run_id", "")),
            result=loads(row.get("result_json", "{}"), {}),
            warnings=loads(row.get("warnings_json", ""), []),
            error=str(row.get("error", "")))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
