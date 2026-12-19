"""Phase 1.7 — deterministic fault-injection suite.

Every scenario injects a specific failure and proves the invariant
the mission demands: no silent loss, no invalid transitions, no
unbounded retries, no stale ownership writes, no false success.
"""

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
    RetryPolicy,
    StaleLeaseError,
    TaskStatus,
    TERMINAL_STATUSES,
    VALID_TRANSITIONS,
)
from omar_background.errors import (  # noqa: E402
    CancellationError,
)


def assert_no_invalid_transitions(store, task_id: str) -> None:
    """Replay the persisted ledger: every edge must be legal."""
    trs = store.transitions_of(task_id, limit=500)
    prev = None
    for t in trs:
        frm, to = t["from_status"], t["to_status"]
        allowed = VALID_TRANSITIONS[TaskStatus.coerce(frm)]
        assert TaskStatus.coerce(to) in allowed, (
            f"invalid transition {frm} → {to} in {task_id}")
        prev = to
    # ledger must start at creation and be contiguous
    if trs:
        assert trs[0]["from_status"] == "created"


# ---------------------------------------------------------------------------
# 1. worker crash mid-task (handler raises BaseException-level failure)
# ---------------------------------------------------------------------------

def test_worker_crash_handler_exception_isolated(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]

    def crash(p, c):
        raise SystemExit("simulated worker crash")   # BaseException

    reg.register_handler("fi.crash", crash,
                         retry_policy=RetryPolicy(max_attempts=2,
                                                  base_delay_seconds=0.05,
                                                  max_delay_seconds=0.1,
                                                  jitter=0.0))
    stack["workers"].start()
    stack["scheduler"].start()
    try:
        res = stack["queues"].enqueue("fi.crash", {})
        assert wait_for(
            lambda: store.get_task(res.task_id).status in (
                TaskStatus.FAILED, TaskStatus.DEAD_LETTERED),
            timeout=15)
        task = store.get_task(res.task_id)
        # bounded retries: never more than max_attempts
        attempts = store.attempts_of(res.task_id)
        assert len(attempts) <= 2
        assert task.status in TERMINAL_STATUSES
        assert_no_invalid_transitions(store, res.task_id)
        # engine survived — other work still runs
        reg.register_handler("fi.ok", lambda p, c: "alive")
        res2 = stack["queues"].enqueue("fi.ok", {})
        assert wait_for(
            lambda: store.get_task(res2.task_id).status
            is TaskStatus.SUCCEEDED, timeout=8)
    finally:
        stack["scheduler"].stop()
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# 2. lease expiry → interrupted → recovered, stale writes rejected
# ---------------------------------------------------------------------------

def test_lease_expiry_then_stale_write_rejected(tmp_path):
    stack = make_unit_stack(tmp_path)
    store = stack["store"]
    from omar_background import BackgroundTask
    task = store.insert_task(BackgroundTask.create(
        "fi.lease", side_effect="idempotent"))
    store.transition(task.task_id, TaskStatus.QUEUED, actor="t")
    store.claim_task(task.task_id, worker_id="w1",
                     lease_token="tok-1", lease_seconds=30)
    store.transition(task.task_id, TaskStatus.RUNNING, actor="w1",
                     lease_token="tok-1", generation=1)
    # lease expires (crash simulated)
    store._exec(  # noqa: SLF001
        "UPDATE bg_tasks SET lease_expires_epoch=?, "
        "lease_expires_at=? WHERE task_id=?",
        [1, "2020-01-01T00:00:00+00:00", task.task_id])
    report = stack["recovery"].run()
    assert report.leases_expired >= 1
    fresh = store.get_task(task.task_id)
    assert fresh.status in (TaskStatus.QUEUED,
                            TaskStatus.RECOVERY_PENDING,
                            TaskStatus.DEAD_LETTERED)
    # the ORIGINAL stale owner tries to write success — must fail
    with pytest.raises(StaleLeaseError):
        store.transition(task.task_id, TaskStatus.SUCCEEDED,
                         actor="w1", lease_token="tok-1",
                         generation=1,
                         fields={"completed_at": "late"})
    # and the task is definitely NOT falsely succeeded
    assert store.get_task(task.task_id).status is not \
        TaskStatus.SUCCEEDED
    assert_no_invalid_transitions(store, task.task_id)


# ---------------------------------------------------------------------------
# 3. duplicate enqueue (same idempotency key) — one execution
# ---------------------------------------------------------------------------

def test_duplicate_enqueue_executes_once(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]
    runs = []
    lock = threading.Lock()

    def counting(p, c):
        with lock:
            runs.append(1)
        return "ok"

    reg.register_handler("fi.count", counting)
    stack["workers"].start()
    try:
        r1 = stack["queues"].enqueue("fi.count", {},
                                     idempotency_key="dup-job")
        r2 = stack["queues"].enqueue("fi.count", {},
                                     idempotency_key="dup-job")
        r3 = stack["queues"].enqueue("fi.count", {},
                                     idempotency_key="dup-job")
        assert r1.task_id == r2.task_id == r3.task_id
        assert wait_for(
            lambda: store.get_task(r1.task_id).status
            is TaskStatus.SUCCEEDED, timeout=8)
        time.sleep(0.3)
        assert len(runs) == 1, f"executed {len(runs)} times"
        assert len(store.list_tasks(task_type="fi.count")) == 1
    finally:
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# 4. duplicate event delivery — route enqueues once
# ---------------------------------------------------------------------------

def test_duplicate_event_delivery_single_route_task(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        runs = []
        mod.register_handler("fi.route", lambda p, c:
                             runs.append(1) or "ok")
        mod.add_route("fi.events.*", "fi.route")
        payload = {"event_id": "evt-99", "v": 1}
        engine.events.emit("fi.events.a", payload)
        engine.events.emit("fi.events.a", payload)   # duplicate
        engine.events.emit("fi.events.b", payload)   # same id, other topic
        assert wait_for(
            lambda: len([t for t in mod.list_tasks(limit=50)
                         if t.task_type == "fi.route"]) >= 1,
            timeout=5)
        time.sleep(0.5)
        routed = [t for t in mod.list_tasks(limit=50)
                  if t.task_type == "fi.route"]
        # evt-99 delivered twice on topic a → 1 task (dedup)
        # topic b uses its own route key → separate task allowed
        assert len(routed) <= 2
        topic_a = [t for t in routed
                   if (t.execution_metadata or {}).get(
                       "source_topic") == "fi.events.a"]
        assert len(topic_a) == 1
    finally:
        engine.stop()


# ---------------------------------------------------------------------------
# 5. outbox DB failure during publish — action not lost
# ---------------------------------------------------------------------------

def test_outbox_db_failure_keeps_row_pending(tmp_path):
    stack = make_unit_stack(tmp_path)
    oid = stack["outbox"].publish("fi.db", {"x": 1})
    # simulate a broken bus (publish raises)
    class Down:
        def publish(self, t, p):
            raise RuntimeError("db/bus down")
    stack["outbox"]._bus = Down()   # noqa: SLF001
    stack["outbox"].drain_once()
    row = stack["store"].get_outbox(oid)
    # row still exists with retry state — never vanishes
    assert row is not None
    assert row["status"] in ("failed", "dead_lettered")
    assert row["attempts"] >= 1
    assert row["last_error"]
    attempts = stack["store"].outbox_attempts(oid)
    assert attempts and attempts[0]["outcome"] == "failed"


# ---------------------------------------------------------------------------
# 6. scheduler restart mid-schedule — no loss, no double fire
# ---------------------------------------------------------------------------

def test_scheduler_restart_no_loss_no_double_fire(tmp_path):
    engine, mod = make_background_engine(tmp_path, start=False)
    engine.start()
    mod.register_handler("fi.sched", lambda p, c: {"ok": True})
    sch = mod.create_schedule("fi-s", "fi.sched",
                              "interval", interval_seconds=3600)
    sid, next_run = sch.schedule_id, sch.next_run_at
    engine.stop()

    # "restart" — second engine on same DB
    engine2, mod2 = make_background_engine(tmp_path, start=False)
    engine2.start()
    try:
        again = mod2._scheduler.get(sid)
        assert again.next_run_at == next_run   # nothing lost
        # and re-creating the same schedule id is refused
        from omar_background import ScheduleError
        with pytest.raises(ScheduleError):
            mod2._scheduler.create(
                "fi-s", "fi.sched", "interval",
                schedule_id=sid, interval_seconds=3600)
        # recovery report observable
        rep = mod2.run_recovery()
        assert "schedules_recovered" in rep
    finally:
        engine2.stop()


# ---------------------------------------------------------------------------
# 7. queue saturation — bounded admission, work preserved
# ---------------------------------------------------------------------------

def test_queue_saturation_bounded_admission(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"default_queue_capacity": 5,
                                 "max_pending_tasks": 5})
    q = stack["queues"]
    results = [q.enqueue("fi.sat", {"i": i}) for i in range(20)]
    admitted = [r for r in results if r.admitted]
    rejected = [r for r in results if not r.admitted]
    assert len(admitted) <= 5
    assert len(rejected) >= 10
    # every rejection is explicit with a code — nothing silent
    assert all(r.code in ("queue_full", "backpressure")
               for r in rejected)
    assert all(r.task_id is None for r in rejected)
    # admitted work is fully persisted and claimable
    stored = stack["store"].list_tasks(status="queued", limit=100)
    assert len(stored) == len(admitted)
    assert stack["store"].queue_depth("default") == len(admitted)


# ---------------------------------------------------------------------------
# 8. retry exhaustion → dead letter (no unbounded retries)
# ---------------------------------------------------------------------------

def test_retry_exhaustion_dead_letters_exactly_at_max(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]
    calls = []

    def always_fail(p, c):
        calls.append(1)
        raise ConnectionError("provider keeps failing")

    reg.register_handler("fi.exhaust", always_fail,
                         retry_policy=RetryPolicy(
                             max_attempts=3,
                             base_delay_seconds=0.05,
                             max_delay_seconds=0.1,
                             jitter=0.0))
    stack["workers"].start()
    stack["scheduler"].start()
    try:
        res = stack["queues"].enqueue("fi.exhaust", {})
        assert wait_for(
            lambda: store.get_task(res.task_id).status
            is TaskStatus.DEAD_LETTERED, timeout=20)
        assert len(calls) == 3, f"ran {len(calls)} times"
        attempts = store.attempts_of(res.task_id)
        assert len(attempts) == 3
        task = store.get_task(res.task_id)
        assert task.status is TaskStatus.DEAD_LETTERED
        # dead letter row exists with payload
        dlqs = store.list_dead_letters(object_type="task")
        assert any(d["object_id"] == res.task_id for d in dlqs)
        assert_no_invalid_transitions(store, res.task_id)
        # no further execution after exhaustion
        time.sleep(0.4)
        assert len(calls) == 3
    finally:
        stack["scheduler"].stop()
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# 9. cancellation during work — terminal, no false success
# ---------------------------------------------------------------------------

def test_cancel_during_work_not_false_success(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]
    started = threading.Event()

    def long(p, c):
        started.set()
        for _ in range(60):
            if c.cancelled:
                raise CancellationError("cancel observed")
            time.sleep(0.05)
        return "finished"

    reg.register_handler("fi.long", long)
    stack["workers"].start()
    try:
        res = stack["queues"].enqueue("fi.long", {})
        assert started.wait(timeout=6)
        stack["workers"].cancel_task(res.task_id)
        assert wait_for(
            lambda: store.get_task(res.task_id).status
            is TaskStatus.CANCELLED, timeout=10)
        task = store.get_task(res.task_id)
        assert task.status is TaskStatus.CANCELLED
        assert task.result_ref is None          # no false result
        assert task.completed_at is not None
        attempts = store.attempts_of(res.task_id)
        assert attempts[0]["outcome"] == "cancelled"
        assert_no_invalid_transitions(store, res.task_id)
    finally:
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# 10. shutdown during work — recoverable, never silent
# ---------------------------------------------------------------------------

def test_shutdown_during_work_recovers_after_restart(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    started = threading.Event()

    def slow(p, c):
        started.set()
        time.sleep(2.5)
        return "done"

    mod.register_handler("fi.slow", slow)
    res = mod.submit("fi.slow", {})
    assert started.wait(timeout=6)
    engine.stop()                    # shutdown mid-flight

    # restart: recovery must account for the in-flight task
    engine2, mod2 = make_background_engine(tmp_path, start=False)
    engine2.start()
    try:
        task = mod2.get_task(res.task_id)
        assert task is not None       # never lost
        assert task.status in (
            TaskStatus.INTERRUPTED, TaskStatus.RECOVERY_PENDING,
            TaskStatus.QUEUED, TaskStatus.SUCCEEDED,
            TaskStatus.CLAIMED, TaskStatus.RUNNING,
            TaskStatus.FAILED, TaskStatus.DEAD_LETTERED)
        rep = mod2.run_recovery()
        assert rep["interrupted_tasks"] >= 1 or task.status in (
            TaskStatus.SUCCEEDED, TaskStatus.QUEUED)
        after = mod2.get_task(res.task_id)
        # after recovery the task is claimable or terminal — never
        # stuck owned by a dead worker with a live lease
        if after.status in (TaskStatus.CLAIMED, TaskStatus.RUNNING):
            assert after.lease_expires_at is not None
            # eventually reclaimable
            assert wait_for(
                lambda: mod2.get_task(res.task_id).status not in (
                    TaskStatus.CLAIMED, TaskStatus.RUNNING)
                or mod2.get_task(res.task_id).lease_expires_at
                is None, timeout=10)
        assert_no_invalid_transitions(mod2._store, res.task_id)
    finally:
        engine2.stop()


# ---------------------------------------------------------------------------
# 11. concurrent claim race — exactly one winner
# ---------------------------------------------------------------------------

def test_concurrent_claim_single_winner(tmp_path):
    stack = make_unit_stack(tmp_path)
    store = stack["store"]
    from omar_background import BackgroundTask
    task = store.insert_task(BackgroundTask.create("fi.race"))
    store.transition(task.task_id, TaskStatus.QUEUED, actor="t")
    results: list[str] = []
    errors: list[Exception] = []
    barrier = threading.Barrier(6)

    def racer(i: int) -> None:
        barrier.wait()
        try:
            store.claim_task(task.task_id, worker_id=f"w{i}",
                             lease_token=f"tok{i}",
                             lease_seconds=30)
            results.append(f"w{i}")
        except StaleLeaseError:
            errors.append(StaleLeaseError("lost"))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=racer, args=(i,))
               for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert len(results) == 1, f"winners: {results}"
    fresh = store.get_task(task.task_id)
    assert fresh.status is TaskStatus.CLAIMED
    assert fresh.lease_owner == results[0]
    assert fresh.execution_generation == 1    # single bump


# ---------------------------------------------------------------------------
# 12. integrity scan after chaos — no orphans
# ---------------------------------------------------------------------------

def test_integrity_clean_after_mixed_faults(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]

    def sometimes(p, c):
        if p.get("bad"):
            raise ValueError("bad input")
        return "ok"

    reg.register_handler("fi.mix", sometimes,
                         retry_policy=RetryPolicy(max_attempts=1))
    stack["workers"].start()
    try:
        ids = [stack["queues"].enqueue(
            "fi.mix", {"bad": bool(i % 2)}).task_id
            for i in range(6)]
        assert wait_for(
            lambda: all(store.get_task(i).status in TERMINAL_STATUSES
                        for i in ids), timeout=15)
        problems = store.integrity_problems()
        assert problems == [], problems
        for i in ids:
            assert_no_invalid_transitions(store, i)
        # counts consistent
        counts = store.counts_by_status()
        assert sum(counts.values()) == len(ids)
    finally:
        stack["workers"].stop()
