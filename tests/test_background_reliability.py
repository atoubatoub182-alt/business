"""Phase 1.7 — reliability: retry classification, recovery report,
monitor metrics, honest health, resource limits."""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from background_utils import (  # noqa: E402
    make_background_engine,
    make_unit_stack,
    wait_for,
)

from omar_background import (  # noqa: E402
    BackgroundConfig,
    FailureCategory,
    Priority,
    RetryPolicy,
    SideEffect,
    TaskStatus,
    classify_failure,
    decide_retry,
)
from omar_background.errors import (  # noqa: E402
    BackgroundUnavailableError,
    CancellationError,
    TaskTimeoutError,
    TaskValidationError,
)
from omar_core.health import HealthStatus  # noqa: E402


# ---------------------------------------------------------------------------
# failure classification (deterministic, no network)
# ---------------------------------------------------------------------------

def test_classification_rules():
    assert classify_failure(TaskValidationError("x")) is \
        FailureCategory.VALIDATION
    assert classify_failure(TaskTimeoutError("x")) is \
        FailureCategory.TIMEOUT
    assert classify_failure(CancellationError("x")) is \
        FailureCategory.CANCELLATION
    assert classify_failure(BackgroundUnavailableError("x")) is \
        FailureCategory.PROVIDER_UNAVAILABLE
    assert classify_failure(TypeError("x")) is \
        FailureCategory.PERMANENT
    assert classify_failure(ValueError("x")) is \
        FailureCategory.PERMANENT
    assert classify_failure(ConnectionError("x")) is \
        FailureCategory.TRANSIENT
    # rate-limit naming conventions
    class RateLimitError(Exception):
        pass
    assert classify_failure(RateLimitError("429 too many")) is \
        FailureCategory.RATE_LIMITED
    assert classify_failure(RuntimeError("mystery")) is \
        FailureCategory.UNKNOWN


def test_decide_retry_bounded_and_classified():
    rp = RetryPolicy(max_attempts=3, base_delay_seconds=1.0,
                     jitter=0.0)
    # permanent → fail immediately
    d = decide_retry(attempt_no=1, max_attempts=3, policy=rp,
                     category=FailureCategory.VALIDATION)
    assert d.action == "fail"
    # transient → retry with backoff
    d = decide_retry(attempt_no=1, max_attempts=3, policy=rp,
                     category=FailureCategory.TRANSIENT)
    assert d.action == "retry" and d.delay_seconds >= 1.0
    # last attempt → dead letter (bounded)
    d = decide_retry(attempt_no=3, max_attempts=3, policy=rp,
                     category=FailureCategory.TRANSIENT)
    assert d.action == "dead_letter"
    # explicit retry-after wins
    d = decide_retry(attempt_no=1, max_attempts=3, policy=rp,
                     category=FailureCategory.RATE_LIMITED,
                     retry_after_seconds=7.5)
    assert d.action == "retry" and d.delay_seconds == 7.5
    # cancellation → cancel, never retry
    d = decide_retry(attempt_no=1, max_attempts=3, policy=rp,
                     category=FailureCategory.CANCELLATION)
    assert d.action == "cancel"


def test_backoff_grows_exponentially_and_caps():
    rp = RetryPolicy(max_attempts=10, base_delay_seconds=2.0,
                     max_delay_seconds=10.0, jitter=0.0)
    assert rp.delay_for(1) == 2.0
    assert rp.delay_for(2) == 4.0
    assert rp.delay_for(3) == 8.0
    assert rp.delay_for(4) == 10.0        # capped
    assert rp.delay_for(9) == 10.0


def test_jitter_deterministic_with_injected_random():
    rp = RetryPolicy(max_attempts=5, base_delay_seconds=4.0,
                     max_delay_seconds=60.0, jitter=0.25)
    low = rp.delay_for(1, random_fn=lambda: 0.0)   # 4 - 1 = 3
    high = rp.delay_for(1, random_fn=lambda: 1.0)  # 4 + 1 = 5
    assert abs(low - 3.0) < 1e-9
    assert abs(high - 5.0) < 1e-9


def test_retry_after_hint_extracted():
    class E(Exception):
        retry_after = 3.0
    assert __import__("omar_background.retry",
                     fromlist=["retry_after_of"]).retry_after_of(
                         E()) == 3.0


# ---------------------------------------------------------------------------
# recovery report
# ---------------------------------------------------------------------------

def test_recovery_report_shape_and_audit(tmp_path):
    stack = make_unit_stack(tmp_path)
    rep = stack["recovery"].run()
    d = rep.as_dict()
    for key in ("interrupted_tasks", "requeued", "unsafe_manual",
                "leases_expired", "retry_wait_promoted",
                "workflows_recovered", "schedules_recovered",
                "outbox_pending", "problems"):
        assert key in d
    # audit row durable
    audits = stack["store"].list_audit(action="recovery.completed")
    assert audits
    # event emitted after durable update
    topics = [e for e, _ in stack["events"]]
    assert "background.recovery_completed" in topics


def test_at_most_once_interrupt_never_rerun(tmp_path):
    """Interrupted at_most_once tasks must NOT be silently re-run."""
    stack = make_unit_stack(tmp_path)
    store = stack["store"]
    from omar_background import BackgroundTask
    task = store.insert_task(BackgroundTask.create(
        "fi.atmost", side_effect=SideEffect.AT_MOST_ONCE))
    store.transition(task.task_id, TaskStatus.QUEUED, actor="t")
    store.claim_task(task.task_id, worker_id="w",
                     lease_token="tok", lease_seconds=30)
    store.transition(task.task_id, TaskStatus.RUNNING, actor="w",
                     lease_token="tok", generation=1)
    store._exec(  # noqa: SLF001 — force lease expiry
        "UPDATE bg_tasks SET lease_expires_epoch=1 WHERE task_id=?",
        [task.task_id])
    rep = stack["recovery"].run()
    assert rep.unsafe_manual >= 1
    fresh = store.get_task(task.task_id)
    assert fresh.status in (TaskStatus.DEAD_LETTERED,
                            TaskStatus.FAILED)
    # and it is never QUEUED (would re-run)
    assert fresh.status is not TaskStatus.QUEUED
    dlqs = store.list_dead_letters(object_type="task")
    assert any(d["object_id"] == task.task_id for d in dlqs)


def test_pure_interrupted_task_requeued(tmp_path):
    stack = make_unit_stack(tmp_path)
    store = stack["store"]
    from omar_background import BackgroundTask
    task = store.insert_task(BackgroundTask.create(
        "fi.pure", side_effect=SideEffect.PURE))
    store.transition(task.task_id, TaskStatus.QUEUED, actor="t")
    store.claim_task(task.task_id, worker_id="w",
                     lease_token="tok", lease_seconds=30)
    store.transition(task.task_id, TaskStatus.RUNNING, actor="w",
                     lease_token="tok", generation=1)
    store._exec(  # noqa: SLF001
        "UPDATE bg_tasks SET lease_expires_epoch=1 WHERE task_id=?",
        [task.task_id])
    rep = stack["recovery"].run()
    assert rep.requeued >= 1
    fresh = store.get_task(task.task_id)
    assert fresh.status is TaskStatus.QUEUED
    assert fresh.lease_token is None


# ---------------------------------------------------------------------------
# monitoring & honest health
# ---------------------------------------------------------------------------

def test_monitor_counters_track_lifecycle(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, monitor = stack["registry"], stack["monitor"]
    reg.register_handler("m.ok", lambda p, c: "fine")
    reg.register_handler("m.bad", lambda p, c:
                         (_ for _ in ()).throw(ValueError("no")))
    from omar_background import RetryPolicy as RP
    reg.register_handler("m.bad2", lambda p, c:
                         (_ for _ in ()).throw(ValueError("no")),
                         retry_policy=RP(max_attempts=1))
    stack["workers"].start()
    try:
        r1 = stack["queues"].enqueue("m.ok", {})
        r2 = stack["queues"].enqueue("m.bad", {})
        assert wait_for(
            lambda: stack["store"].get_task(r1.task_id).status
            is TaskStatus.SUCCEEDED, timeout=8)
        assert wait_for(
            lambda: stack["store"].get_task(r2.task_id).status
            in (TaskStatus.FAILED, TaskStatus.DEAD_LETTERED),
            timeout=8)
        snap = monitor.snapshot()
        m = snap["reliability"]["metrics"]
        assert m["enqueued"] >= 2
        assert m["completed"] >= 1
        assert m["failed"] >= 1
        assert m["avg_completion_ms"] >= 0
        assert m["uptime_seconds"] > 0
        # by_status is a complete picture
        assert snap["tasks"]["by_status"].get("succeeded", 0) >= 1
        # recent events bounded
        assert len(snap["recent_events"]) <= 20
    finally:
        stack["workers"].stop()


def test_health_ok_when_clean(tmp_path):
    stack = make_unit_stack(tmp_path)
    h = stack["monitor"].health()
    assert h.status is HealthStatus.OK
    assert h.message
    names = [c["name"] for c in h.details["checks"]]
    assert "queue_backlog" in names
    assert "dead_letters" in names
    assert "workers" in names


def test_health_flags_dead_letters(tmp_path):
    stack = make_unit_stack(tmp_path)
    from omar_background import DeadLetter
    dl = DeadLetter.create("task", "tsk-x", "boom", "transient")
    stack["store"].add_dead_letter({
        "dlq_id": dl.dlq_id, "object_type": dl.object_type,
        "object_id": dl.object_id, "reason": dl.reason,
        "error_category": dl.error_category,
        "payload_json": "{}", "created_at": dl.created_at,
        "retried": 0, "version": 1})
    stack["monitor"]._max_dlq = 0   # noqa: SLF001 — force threshold
    h = stack["monitor"].health()
    assert h.status is HealthStatus.FAILED
    assert "dead_letters" in h.message


def test_health_flags_old_backlog(tmp_path):
    stack = make_unit_stack(tmp_path)
    from omar_background import BackgroundTask
    t = stack["store"].insert_task(BackgroundTask.create("h.old"))
    stack["store"].transition(t.task_id, TaskStatus.QUEUED,
                              actor="t")
    stack["store"]._exec(  # noqa: SLF001 — backdate 1 hour
        "UPDATE bg_tasks SET created_epoch=? WHERE task_id=?",
        [int(time.time()) - 3600, t.task_id])
    stack["monitor"]._max_pending_age = 60.0  # noqa: SLF001
    h = stack["monitor"].health()
    assert h.status in (HealthStatus.DEGRADED, HealthStatus.FAILED)
    checks = {c["name"]: c for c in h.details["checks"]}
    assert checks["queue_backlog"]["healthy"] is False


def test_health_flags_emergency_pause(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        mod._workers.pause_all()
        h = mod.health()
        assert h.status in (HealthStatus.DEGRADED,
                            HealthStatus.FAILED)
        mod._workers.resume_all()
        h2 = mod.health()
        assert h2.status in (HealthStatus.OK, HealthStatus.DEGRADED)
    finally:
        engine.stop()


def test_snapshot_includes_all_component_sections(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        snap = mod.snapshot()
        for section in ("tasks", "queues", "workers", "scheduler",
                        "workflows", "outbox", "reliability",
                        "recent_events"):
            assert section in snap
        assert isinstance(snap["tasks"]["by_status"], dict)
        assert isinstance(snap["queues"], list)
    finally:
        engine.stop()


# ---------------------------------------------------------------------------
# resource limits
# ---------------------------------------------------------------------------

def test_config_resource_limits_documented_and_enforced(tmp_path):
    cfg = BackgroundConfig(
        max_payload_bytes=1024, max_fan_out=10,
        global_concurrency=2, per_type_concurrency=1,
        max_workflow_nodes=50, max_workflow_depth=10)
    d = cfg.as_dict()
    assert d["max_payload_bytes"] == 1024
    assert d["global_concurrency"] == 2
    # module rejects config beyond limits at boot
    engine, mod = make_background_engine(
        tmp_path, module_cfg={"max_fan_out": 3})
    mod.register_handler("t.x", lambda p, c: "ok")
    try:
        assert mod._config.max_fan_out == 3   # type: ignore
        from omar_background import WorkflowLimitError
        with pytest.raises(WorkflowLimitError):
            mod.start_workflow("big", [
                {"node_key": "f", "task_type": "t.x",
                 "max_fan_out": 50}],
                input={"items": list(range(5))})
    finally:
        engine.stop()


def test_module_rejects_fan_out_beyond_config(tmp_path):
    engine, mod = make_background_engine(
        tmp_path, module_cfg={"max_fan_out": 2})
    mod.register_handler("t.x", lambda p, c: "ok")
    try:
        from omar_background import WorkflowLimitError
        with pytest.raises(WorkflowLimitError):
            mod.start_workflow("fan", [{
                "node_key": "f", "task_type": "t.x",
                "fan_out_field": "input.items"}],
                input={"items": [1, 2, 3, 4]})
    finally:
        engine.stop()


# ---------------------------------------------------------------------------
# side-effect declaration is honored end-to-end
# ---------------------------------------------------------------------------

def test_side_effect_recorded_on_task(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        mod.register_handler("se.pure", lambda p, c: "x",
                             side_effect=SideEffect.PURE)
        res = mod.submit("se.pure", {})
        task = mod.get_task(res.task_id)
        assert task.side_effect is SideEffect.PURE
        # registered default flows into the task row
        res2 = mod.submit("se.pure", {})
        assert mod.get_task(res2.task_id).side_effect is \
            SideEffect.PURE
    finally:
        engine.stop()
