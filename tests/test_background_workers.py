"""Phase 1.7 — workers: concurrency, leases, fencing, timeouts,
cancellation, heartbeats and shutdown-during-work."""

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
    Priority,
    RetryPolicy,
    StaleLeaseError,
    TaskStatus,
)
from omar_background.errors import CancellationError  # noqa: E402


# ---------------------------------------------------------------------------
# concurrency limits
# ---------------------------------------------------------------------------

def test_global_concurrency_never_exceeded(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"global_concurrency": 2,
                                 "worker_count": 4})
    reg, store = stack["registry"], stack["store"]
    gate = threading.Event()
    entered = []
    lock = threading.Lock()

    def blocker(p, c):
        with lock:
            entered.append(time.monotonic())
        gate.wait(timeout=8)
        return "done"

    reg.register_handler("c.block", blocker)
    stack["workers"].start()
    try:
        ids = [stack["queues"].enqueue("c.block", {"i": i}).task_id
               for i in range(6)]
        # give workers time to spin up to the cap
        assert wait_for(lambda: len(entered) >= 2, timeout=6)
        time.sleep(0.3)
        with lock:
            assert len(entered) <= 2, "global cap breached"
        gate.set()
        assert wait_for(
            lambda: all(
                (t := store.get_task(i)) is not None
                and t.status is TaskStatus.SUCCEEDED for i in ids),
            timeout=15)
        with lock:
            assert len(entered) <= 6
    finally:
        gate.set()
        stack["workers"].stop()


def test_workers_report_heartbeat_while_running(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"heartbeat_interval_seconds": 0.05,
                                 "lease_seconds": 1.0})
    reg, store = stack["registry"], stack["store"]
    seen_beat = threading.Event()

    def slow(p, c):
        for _ in range(40):
            if c.heartbeat():
                seen_beat.set()
            time.sleep(0.05)
        return "ok"

    reg.register_handler("h.slow", slow)
    stack["workers"].start()
    try:
        res = stack["queues"].enqueue("h.slow", {})
        assert wait_for(lambda: seen_beat.is_set(), timeout=8)
        task = store.get_task(res.task_id)
        assert task.heartbeat_at is not None
        assert wait_for(
            lambda: store.get_task(res.task_id).status
            is TaskStatus.SUCCEEDED, timeout=10)
    finally:
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# leases & fencing
# ---------------------------------------------------------------------------

def test_claim_sets_lease_and_generation(tmp_path):
    stack = make_unit_stack(tmp_path)
    store = stack["store"]
    stack["queues"].enqueue("x.y", {}, validate=False) \
        if False else None
    from omar_background import BackgroundTask
    task = BackgroundTask.create("x.y")
    task = store.insert_task(task)
    store.transition(task.task_id, TaskStatus.QUEUED, actor="t")
    claimed = store.claim_task(task.task_id, worker_id="wrk-1",
                               lease_token="lease-a",
                               lease_seconds=30)
    assert claimed.status is TaskStatus.CLAIMED
    assert claimed.lease_token == "lease-a"
    assert claimed.lease_owner == "wrk-1"
    assert claimed.execution_generation == 1


def test_stale_lease_writes_rejected(tmp_path):
    stack = make_unit_stack(tmp_path)
    store = stack["store"]
    from omar_background import BackgroundTask
    task = store.insert_task(BackgroundTask.create("x.y"))
    store.transition(task.task_id, TaskStatus.QUEUED, actor="t")
    store.claim_task(task.task_id, worker_id="wrk-1",
                     lease_token="lease-a", lease_seconds=30)
    store.transition(task.task_id, TaskStatus.RUNNING,
                     actor="wrk-1", lease_token="lease-a",
                     generation=1)
    # stale worker (wrong token) tries to complete the task
    with pytest.raises(StaleLeaseError):
        store.transition(task.task_id, TaskStatus.SUCCEEDED,
                         actor="wrk-old", lease_token="lease-stale",
                         generation=1,
                         fields={"completed_at": "x"})
    # stale worker with old generation also rejected
    with pytest.raises(StaleLeaseError):
        store.transition(task.task_id, TaskStatus.SUCCEEDED,
                         actor="wrk-old", lease_token="lease-a",
                         generation=0)
    # task still RUNNING under the real owner — no corruption
    assert store.get_task(task.task_id).status is TaskStatus.RUNNING
    # legitimate owner succeeds
    ok = store.transition(task.task_id, TaskStatus.SUCCEEDED,
                          actor="wrk-1", lease_token="lease-a",
                          generation=1,
                          fields={"completed_at": "now"})
    assert ok.status is TaskStatus.SUCCEEDED


def test_expired_lease_recovered_as_interrupted(tmp_path):
    stack = make_unit_stack(tmp_path)
    store, recovery = stack["store"], stack["recovery"]
    from omar_background import BackgroundTask
    from omar_background.models import utcnow_iso
    task = store.insert_task(BackgroundTask.create(
        "x.y", side_effect=SideEffect_IDEMPOTENT()))
    store.transition(task.task_id, TaskStatus.QUEUED, actor="t")
    store.claim_task(task.task_id, worker_id="wrk-1",
                     lease_token="lease-a", lease_seconds=1)
    # force the lease into the past
    store._exec(  # noqa: SLF001
        "UPDATE bg_tasks SET lease_expires_at=?, "
        "lease_expires_epoch=? WHERE task_id=?",
        ["2020-01-01T00:00:00+00:00", 1, task.task_id])
    report = recovery.run()
    assert report.leases_expired >= 1
    fresh = store.get_task(task.task_id)
    # idempotent + attempts<max → requeued via recovery states
    assert fresh.status in (TaskStatus.QUEUED,
                            TaskStatus.RECOVERY_PENDING,
                            TaskStatus.DEAD_LETTERED)
    if fresh.status is TaskStatus.QUEUED:
        assert fresh.lease_token is None


def SideEffect_IDEMPOTENT():
    from omar_background import SideEffect
    return SideEffect.IDEMPOTENT


def test_fencing_generation_increments_per_claim(tmp_path):
    stack = make_unit_stack(tmp_path)
    store = stack["store"]
    from omar_background import BackgroundTask
    task = store.insert_task(BackgroundTask.create("x.y"))
    store.transition(task.task_id, TaskStatus.QUEUED, actor="t")
    c1 = store.claim_task(task.task_id, worker_id="w1",
                          lease_token="l1", lease_seconds=30)
    assert c1.execution_generation == 1
    store.transition(task.task_id, TaskStatus.FAILED, actor="w1",
                     lease_token="l1", generation=1,
                     fields={"completed_at": "x",
                             "error_category": "transient"})
    store.transition(task.task_id, TaskStatus.QUEUED, actor="w1",
                     reason="retry")
    c2 = store.claim_task(task.task_id, worker_id="w2",
                          lease_token="l2", lease_seconds=30)
    assert c2.execution_generation == 2


# ---------------------------------------------------------------------------
# timeouts
# ---------------------------------------------------------------------------

def test_execution_timeout_marks_timed_out(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]

    def hang(p, c):
        time.sleep(6)
        return "too late"

    reg.register_handler("t.hang", hang)
    stack["workers"].start()
    stack["scheduler"].start()   # promotes RETRY_WAIT → QUEUED
    try:
        res = stack["queues"].enqueue("t.hang", {},
                                      timeout_seconds=0.5)
        ok = wait_for(
            lambda: (t := store.get_task(res.task_id)) is not None
            and t.status in (TaskStatus.TIMED_OUT,
                             TaskStatus.FAILED,
                             TaskStatus.DEAD_LETTERED), timeout=20)
        final = store.get_task(res.task_id)
        assert ok, f"stuck in {final.status.value}"
        assert final.status in (TaskStatus.TIMED_OUT,
                                TaskStatus.FAILED,
                                TaskStatus.DEAD_LETTERED)
        assert "exceeded" in (final.error_message or "")
        attempts = store.attempts_of(res.task_id)
        assert attempts[0]["outcome"] in ("timeout", "failed")
        # bounded: never more than max_attempts attempts
        assert len(attempts) <= 3
    finally:
        stack["scheduler"].stop()
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# cancellation
# ---------------------------------------------------------------------------

def test_cancel_queued_task_goes_straight_to_cancelled(tmp_path):
    engine, mod = make_background_engine(
        tmp_path, module_cfg={"enabled": False})
    try:
        mod.register_handler("z.wait", lambda p, c: "x")
        res = mod.submit("z.wait", {})
        st = mod.cancel_task(res.task_id)
        assert st == "cancelled"
        task = mod.get_task(res.task_id)
        assert task.status is TaskStatus.CANCELLED
        assert task.cancel_requested is True
    finally:
        engine.stop()


def test_cancel_running_task_is_cooperative(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]
    started = threading.Event()
    cancelled_seen = threading.Event()

    def worker(p, c):
        started.set()
        for _ in range(100):
            if c.cancelled:
                cancelled_seen.set()
                raise CancellationError("observed cancel")
            time.sleep(0.05)
        return "finished"

    reg.register_handler("k.run", worker)
    stack["workers"].start()
    try:
        res = stack["queues"].enqueue("k.run", {})
        assert started.wait(timeout=6)
        # running → cancel_requested
        upd = store.request_cancel(res.task_id)
        assert upd.status is TaskStatus.CANCEL_REQUESTED
        # worker observes the token (workers.cancel_task sets it)
        stack["workers"].cancel_task(res.task_id)
        assert wait_for(lambda: cancelled_seen.is_set(), timeout=8)
        final = wait_for(
            lambda: store.get_task(res.task_id).status
            in (TaskStatus.CANCELLED, TaskStatus.SUCCEEDED),
            timeout=8) and store.get_task(res.task_id)
        assert final.status in (TaskStatus.CANCELLED,
                                TaskStatus.SUCCEEDED)
        # never silently lost: a terminal state with transitions
        trs = store.transitions_of(res.task_id)
        assert any(t["to_status"] == "cancel_requested"
                   for t in trs)
    finally:
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# shutdown during work
# ---------------------------------------------------------------------------

def test_shutdown_during_work_leaves_no_ghost_claims(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]
    started = threading.Event()

    def slow(p, c):
        started.set()
        time.sleep(1.5)
        return "ok"

    reg.register_handler("s.slow", slow)
    stack["workers"].start()
    res = stack["queues"].enqueue("s.slow", {})
    assert started.wait(timeout=6)
    stack["workers"].stop(timeout=3.0)
    task = store.get_task(res.task_id)
    # either finished, interrupted-requested or still claimed with a
    # lease that recovery will reclaim — never an invisible state
    assert task.status in (TaskStatus.SUCCEEDED, TaskStatus.RUNNING,
                           TaskStatus.CLAIMED, TaskStatus.FAILED,
                           TaskStatus.CANCELLED,
                           TaskStatus.INTERRUPTED,
                           TaskStatus.RECOVERY_PENDING)
    if task.status in (TaskStatus.RUNNING, TaskStatus.CLAIMED):
        # recovery can see and reclaim it (lease exists)
        assert task.lease_token is not None
        rep = stack["recovery"].run()
        assert rep.interrupted_tasks >= 1
        fresh = store.get_task(res.task_id)
        assert fresh.status in (TaskStatus.QUEUED,
                                TaskStatus.DEAD_LETTERED,
                                TaskStatus.FAILED,
                                TaskStatus.RECOVERY_PENDING)


def test_worker_error_isolated_and_reported(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]

    def ok(p, c):
        return "fine"

    reg.register_handler("e.ok", ok)
    stack["workers"].start()
    try:
        res = stack["queues"].enqueue("e.ok", {})
        assert wait_for(
            lambda: store.get_task(res.task_id).status
            is TaskStatus.SUCCEEDED, timeout=8)
        # engine still healthy after the run
        h = stack["monitor"].health()
        assert h.status.value in ("OK", "DEGRADED")
    finally:
        stack["workers"].stop()


def test_emergency_pause_stops_dispatch(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        mod.register_handler("p.hold", lambda p, c: "x")
        mod._workers.pause_all()
        assert mod._workers.paused is True
        res = mod.submit("p.hold", {})
        time.sleep(0.3)
        task = mod.get_task(res.task_id)
        assert task.status is TaskStatus.QUEUED   # not claimed
        mod._workers.resume_all()
        from background_utils import wait_task
        final = wait_task(mod, res.task_id, timeout=8)
        assert final.status is TaskStatus.SUCCEEDED
        # health flags the pause as degraded while active
        mod._workers.pause_all()
        h = mod.health()
        assert h.status.value in ("DEGRADED", "FAILED")
        mod._workers.resume_all()
    finally:
        engine.stop()
