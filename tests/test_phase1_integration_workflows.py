"""Phase 1 foundation integration workflows A–F.

Deterministic, offline, single-database: the six integration
workflows the foundation audit exercises end-to-end.

  A. boot / dependency / shutdown order
  B. event contracts (outbox bridge + redaction)
  C. persistence compatibility across restart
  D. security boundaries (registry, caps, audit)
  E. cost / rate-limit coordination (budget gate, retry-after)
  F. recovery + health aggregation
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from background_utils import subscribe, wait_for  # noqa: E402

from omar_acquire import DataAcquisitionModule   # noqa: E402
from omar_ai import AIIntelligenceModule         # noqa: E402
from omar_ai.errors import BudgetStoppedError    # noqa: E402
from omar_background import (                   # noqa: E402
    BackgroundModule,
    FailureCategory,
    HandlerNotRegisteredError,
    RetryPolicy,
    SideEffect,
    classify_failure,
    decide_retry,
)
from omar_core import CoreEngine, CoreState     # noqa: E402
from omar_data import DataInfrastructureModule  # noqa: E402
from omar_evidence import EvidenceTruthModule   # noqa: E402
from omar_memory import MemoryKnowledgeModule   # noqa: E402

FAST_BG = {
    "tick_interval_seconds": 0.01,
    "outbox_poll_seconds": 0.05,
    "scheduler_tick_seconds": 0.05,
    "outbox_batch_size": 50,
}


def _cfg(root: Path) -> dict:
    return {"modules": {
        "data.infrastructure": {
            "database": {"path": str(root / "omar.sqlite3")},
            "storage": {"root": str(root / "storage")},
            "backup": {"dir": str(root / "backups")},
        },
        "evidence.truth": {},
        "memory.knowledge": {},
        "ai.intelligence": {
            "providers": [{"id": "mock", "kind": "mock",
                           "models": ["mock-economy", "mock-standard",
                                      "mock-premium"]}],
            "model_tiers": {"mock-economy": "economy",
                            "mock-standard": "standard",
                            "mock-premium": "premium"},
            "retry": {"max_attempts": 3, "base_delay": 0.0,
                      "max_delay": 0.0, "jitter": 0.0},
        },
        "data.acquisition": {},
        "background": dict(FAST_BG),
    }}


def full_stack(root: Path, **bg_over) -> CoreEngine:
    """All six Phase-1 modules on ONE database, started."""
    cfg = _cfg(root)
    cfg["modules"]["background"].update(bg_over)
    engine = CoreEngine(cfg)
    engine.register_module(DataInfrastructureModule())
    engine.register_module(EvidenceTruthModule())
    engine.register_module(MemoryKnowledgeModule())
    engine.register_module(AIIntelligenceModule())
    engine.register_module(DataAcquisitionModule())
    engine.register_module(BackgroundModule())
    engine.start()
    return engine


def wait_status(mod, task_id: str, want: set[str],
                timeout: float = 20.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = mod.get_task(task_id)
        st = task.status.value if task else "<missing>"
        if st in want:
            return st
        time.sleep(0.03)
    task = mod.get_task(task_id)
    return task.status.value if task else "<missing>"


# ------------------------------------------------------------------ A
def test_workflow_a_boot_dependency_shutdown_order(tmp_path):
    engine = full_stack(tmp_path)
    try:
        assert engine.state is CoreState.RUNNING
        # every Phase-1 service resolves after startup
        for name in (
            "data.database", "data.repository", "data.backup",
            "evidence.registry", "claims.registry",
            "memory.fact_repository", "memory.retrieval",
            "ai.inference", "ai.budget",
            "acquisition.engine",
            "background.engine", "background.monitor",
            "background.outbox", "background.scheduler",
            "background.workflows",
        ):
            assert engine.get_service(name) is not None, name
        report = engine.health()
        # all module components report OK on a healthy boot
        bad = [c.name for c in report.components
               if c.name.startswith("module.")
               and c.status.value != "OK"]
        assert bad == [], bad
        assert report.status.value == "OK"
    finally:
        engine.stop()
    # shutdown order leaves a clean, stopped core
    assert engine.state is CoreState.STOPPED
    post = engine.health()
    core = post.component("core")
    assert core is not None and core.status.value == "STOPPED"


# ------------------------------------------------------------------ B
def test_workflow_b_event_contracts(tmp_path):
    engine = full_stack(tmp_path)
    try:
        seen = subscribe(engine, ["background.task_created",
                                  "background.task_succeeded"])
        mod = engine.get_service("background.engine")
        mod.register_handler("wf.b.handler", lambda p, c: {"ok": True})
        secret = "S3CR3T-DO-NOT-LEAK"
        res = mod.submit("wf.b.handler",
                         {"token": secret, "n": 1})
        st = wait_status(mod, res.task_id, {"succeeded"})
        assert st == "succeeded"
        assert wait_for(lambda: any(
            e["topic"] == "background.task_succeeded" for e in seen),
            timeout=15)
        terminal = next(e for e in seen
                        if e["topic"] == "background.task_succeeded")
        # contract: ids/types yes, payload contents never
        assert terminal.get("task_id") == res.task_id
        blob = repr(seen)
        assert secret not in blob
        assert "payload" not in terminal
        # topic naming contract
        assert all(e["topic"].startswith("background.")
                   for e in seen)
    finally:
        engine.stop()


# ------------------------------------------------------------------ C
def test_workflow_c_persistence_and_restart(tmp_path):
    engine1 = full_stack(tmp_path)
    try:
        mod = engine1.get_service("background.engine")
        mod.register_handler("wf.c.handler", lambda p, c: {"v": 7})
        res = mod.submit("wf.c.handler", {})
        assert wait_status(mod, res.task_id, {"succeeded"}) == "succeeded"
        mod.create_queue("custom.q", capacity=10)
    finally:
        engine1.stop()

    # same directory, fresh engine: everything must come back
    engine2 = full_stack(tmp_path)
    try:
        assert engine2.state is CoreState.RUNNING
        mod = engine2.get_service("background.engine")
        task = mod.get_task(res.task_id)
        assert task is not None and task.status.value == "succeeded"
        assert any(q["queue_id"] == "custom.q"
                   for q in mod.snapshot()["queues"])
        # all six modules healthy again on the shared database
        report = engine2.health()
        assert report.status.value == "OK", report.as_dict()
    finally:
        engine2.stop()


# ------------------------------------------------------------------ D
def test_workflow_d_security_boundaries(tmp_path):
    engine = full_stack(tmp_path)
    try:
        mod = engine.get_service("background.engine")
        # 1) only registered handlers execute — no import paths
        for forbidden in ("os.system", "eval", "subprocess.run"):
            with pytest.raises(HandlerNotRegisteredError):
                mod.submit(forbidden, {})
        # 2) payload size cap is enforced at admission
        mod.register_handler("wf.d.handler", lambda p, c: "ok")
        big = "x" * (128 * 1024)
        try:
            res = mod.submit("wf.d.handler", {"blob": big})
        except Exception as exc:                     # typed rejection
            assert "payload" in str(exc).lower() \
                or "size" in str(exc).lower() \
                or "bytes" in str(exc).lower(), exc
        else:
            assert not res.admitted and res.task_id is None
        # 3) route registration writes an audit row
        route = mod.add_route("evidence.recorded", "wf.d.handler")
        rows = mod._store._query(  # noqa: SLF001 — boundary proof
            "SELECT action FROM bg_audit WHERE action=?",
            ["route.added"])
        assert rows, "route.added must be audited"
        assert route["route_id"]
    finally:
        engine.stop()


# ------------------------------------------------------------------ E
def test_workflow_e_cost_and_rate_limit_coordination(tmp_path):
    engine = full_stack(tmp_path)
    try:
        budget = engine.get_service("ai.budget")
        # 1) budget gate: deny wins BEFORE any provider request
        budget.emergency_stop("integration gate")
        with pytest.raises(BudgetStoppedError):
            budget.enforce_precheck()
        # 2) the background path honors the same gate (no bypass)
        mod = engine.get_service("background.engine")
        res = mod.submit("ai.analyze", {"prompt": "summarize"})
        st = wait_status(mod, res.task_id,
                         {"failed", "dead_lettered"})
        assert st in ("failed", "dead_lettered")
        err = (mod.get_task(res.task_id).error_message or "").lower()
        assert "emergency" in err or "budget" in err, err
        # 3) rate limits: classification + explicit retry-after
        class _RateLimitError(Exception):
            pass
        assert classify_failure(_RateLimitError("rate limited")) \
            in ("rate_limited", "provider_unavailable", "unknown")
        d = decide_retry(attempt_no=1, max_attempts=3,
                         policy=RetryPolicy(),
                         category=FailureCategory.RATE_LIMITED,
                         retry_after_seconds=7.0,
                         side_effect=SideEffect.IDEMPOTENT)
        assert d.action == "retry" and d.delay_seconds == 7.0
    finally:
        engine.stop()


# ------------------------------------------------------------------ F
def test_workflow_f_recovery_and_health_aggregation(tmp_path):
    # worker-less stack: the crash simulation must not race heartbeats
    engine = full_stack(tmp_path, worker_count=0)
    try:
        mod = engine.get_service("background.engine")
        mod.register_handler("wf.f.handler", lambda p, c: "x")
        res = mod.submit("wf.f.handler", {})
        # crash simulation: claimed row whose lease expired
        mod._store._exec(  # noqa: SLF001 — fake a dead owner
            "UPDATE bg_tasks SET status='claimed', lease_token='ghost', "
            "lease_expires_at=? WHERE task_id=?",
            [(time.strftime("%Y-%m-%dT%H:%M:%S+00:00",
                            time.gmtime(time.time() - 60))),
             res.task_id])
        report = mod.run_recovery()
        assert report["interrupted_tasks"] == 1
        assert report["requeued"] == 1
        assert report["problems"] == []
        assert mod.get_task(res.task_id).status.value == "queued"

        # health aggregation: module → engine roll-up
        assert mod.health().status.value == "OK"
        healthy = engine.health()
        assert healthy.component("module.background") \
            .status.value == "OK"
        assert healthy.status.value == "OK"

        # a degraded module degrades the aggregate (intentional)
        mod.suspend("integration probe")
        try:
            assert mod.health().status.value == "DEGRADED"
            degraded = engine.health()
            assert degraded.component("module.background") \
                .status.value == "DEGRADED"
            assert degraded.component("modules") \
                .status.value == "DEGRADED"
            assert degraded.status.value == "DEGRADED"
        finally:
            mod.resume()
        assert engine.health().status.value == "OK"
    finally:
        engine.stop()
