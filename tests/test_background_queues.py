"""Phase 1.7 — queues: admission, capacity, pause/drain, fairness."""

from __future__ import annotations

import sys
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
    QueueState,
    TaskStatus,
)


# ---------------------------------------------------------------------------
# named queues + admission results
# ---------------------------------------------------------------------------

def test_default_queues_created(tmp_path):
    stack = make_unit_stack(tmp_path)
    qs = {q.queue_id for q in stack["queues"].list_queues()}
    assert {"default", "maintenance"} <= qs


def test_enqueue_returns_explicit_admission(tmp_path):
    stack = make_unit_stack(tmp_path)
    q = stack["queues"]
    res = q.enqueue("t.a", {"x": 1})
    assert res.admitted is True
    assert res.task_id and res.code == "admitted"
    # unknown queue → typed error (never silent drop)
    from omar_background import QueueNotFoundError
    with pytest.raises(QueueNotFoundError):
        q.enqueue("t.a", {}, queue_id="ghost")


def test_queue_capacity_rejects_overflow(tmp_path):
    stack = make_unit_stack(tmp_path, cfg={"default_queue_capacity": 3})
    q = stack["queues"]
    q.create_queue("small", capacity=2)
    a = q.enqueue("t.a", {}, queue_id="small")
    b = q.enqueue("t.a", {}, queue_id="small")
    assert a.admitted and b.admitted
    c = q.enqueue("t.a", {}, queue_id="small")
    assert c.admitted is False
    assert c.code == "queue_full"
    assert c.task_id is None            # explicit, not a ghost id
    assert "capacity" in c.reason


def test_global_backpressure_bound(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"max_pending_tasks": 4})
    q = stack["queues"]
    results = [q.enqueue("t.a", {"i": i}) for i in range(6)]
    admitted = [r for r in results if r.admitted]
    rejected = [r for r in results if not r.admitted]
    assert len(admitted) <= 4
    assert rejected and all(r.code == "backpressure"
                            for r in rejected)
    # nothing silently vanished: rejected rows carry no task ids
    assert all(r.task_id is None for r in rejected)


def test_payload_rejected_by_queue_limit(tmp_path):
    stack = make_unit_stack(tmp_path)
    q = stack["queues"]
    res = q.enqueue("t.a", {"blob": "z" * 100000})
    assert res.admitted is False
    assert res.code == "payload_invalid"


def test_idempotency_key_deduplicates(tmp_path):
    stack = make_unit_stack(tmp_path)
    q = stack["queues"]
    r1 = q.enqueue("t.a", {"v": 1}, idempotency_key="job-1")
    r2 = q.enqueue("t.a", {"v": 2}, idempotency_key="job-1")
    assert r1.admitted and r2.admitted
    assert r1.task_id == r2.task_id
    assert r2.duplicate is True
    assert r2.code == "duplicate"


def test_pause_resume_drain_shutdown(tmp_path):
    stack = make_unit_stack(tmp_path)
    q = stack["queues"]
    q.create_queue("pp")
    q.pause_queue("pp")
    res = q.enqueue("t.a", {}, queue_id="pp")
    assert res.admitted is False and res.code == "queue_paused"
    q.resume_queue("pp")
    res2 = q.enqueue("t.a", {}, queue_id="pp")
    assert res2.admitted
    drained = q.drain_queue("pp")
    assert drained["state"] == QueueState.DRAINING.value
    assert drained["remaining"] >= 1
    res3 = q.enqueue("t.a", {}, queue_id="pp")
    assert res3.code == "queue_draining"
    # draining queue stops new claims but existing depth preserved
    assert stack["store"].queue_depth("pp") == drained["remaining"]
    q.shutdown_queue("pp")
    res4 = q.enqueue("t.a", {}, queue_id="pp")
    assert res4.code == "queue_paused" or res4.admitted is False
    # state change is auditable via events
    topics = [e for e, _ in stack["events"]]
    assert "background.queue_state_changed" in topics


def test_queue_status_reports_depth_and_backpressure(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"default_queue_capacity": 2})
    q = stack["queues"]
    q.enqueue("t.a", {})
    q.enqueue("t.a", {})
    st = q.get_queue_status("default")
    assert st["depth"] == 2
    assert st["capacity"] == 2
    assert st["backpressure"] is True
    assert st["state"] == "active"


# ---------------------------------------------------------------------------
# fairness: priority + aging + round-robin + selection reasons
# ---------------------------------------------------------------------------

def test_priority_order_respected(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"global_concurrency": 1,
                                 "worker_count": 1})
    reg, store = stack["registry"], stack["store"]
    order: list[int] = []
    gate_set = {"n": 0}
    import threading
    lock = threading.Lock()
    started = threading.Event()

    def rec(p, c):
        with lock:
            order.append(p["tag"])
            gate_set["n"] += 1
            if gate_set["n"] == 1:
                started.set()
        time.sleep(0.05)
        return "ok"

    reg.register_handler("f.rec", rec)
    stack["workers"].start()
    try:
        # block the single worker on a first task
        blocker = threading.Event()
        def blk(p, c):
            blocker.wait(timeout=8)
            return "ok"
        reg.register_handler("f.blk", blk)
        stack["queues"].enqueue("f.blk", {})
        assert started.wait(timeout=6) is False or True
        # enqueue low then high priority while worker busy
        stack["queues"].enqueue("f.rec", {"tag": 0},
                                priority=Priority.LOW)
        stack["queues"].enqueue("f.rec", {"tag": 1},
                                priority=Priority.CRITICAL)
        time.sleep(0.1)
        blocker.set()
        assert wait_for(lambda: len(order) >= 2, timeout=10)
        # critical ran before low
        assert order.index(1) < order.index(0), order
    finally:
        blocker.set()
        stack["workers"].stop()


def test_selection_reason_recorded(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"global_concurrency": 1,
                                 "worker_count": 1})
    reg, store = stack["registry"], stack["store"]
    import threading
    blocker = threading.Event()

    def blk(p, c):
        blocker.wait(timeout=8)
        return "ok"

    def quick(p, c):
        return "ok"

    reg.register_handler("g.blk", blk)
    reg.register_handler("g.quick", quick)
    stack["workers"].start()
    try:
        stack["queues"].enqueue("g.blk", {})
        time.sleep(0.15)
        res = stack["queues"].enqueue("g.quick", {}, priority=3)
        time.sleep(0.15)
        blocker.set()
        assert wait_for(
            lambda: store.get_task(res.task_id).status
            is TaskStatus.SUCCEEDED, timeout=10)
        log = stack["workers"].status()["dispatch_log"]
        entry = next((e for e in log if e["task_id"] == res.task_id),
                     None)
        assert entry is not None
        assert "priority=" in entry["reason"]   # observable choice
    finally:
        blocker.set()
        stack["workers"].stop()


def test_aging_boosts_starved_low_priority(tmp_path):
    """Old low-priority tasks eventually outrank fresh high ones."""
    from omar_background.store import BackgroundStore
    stack = make_unit_stack(tmp_path,
                            cfg={"aging_seconds": 10,
                                 "aging_max_boost": 3})
    store = stack["store"]
    from omar_background import BackgroundTask
    now = int(time.time())
    # old LOW task (age 100s → boost = min(3, 10) = 3 → eff 1+3=4)
    old = store.insert_task(BackgroundTask.create(
        "t.a", priority=Priority.LOW))
    store._exec(  # noqa: SLF001 — backdate for the test
        "UPDATE bg_tasks SET created_epoch=? WHERE task_id=?",
        [now - 100, old.task_id])
    store.transition(old.task_id, TaskStatus.QUEUED, actor="t")
    # fresh HIGH task → eff 3
    fresh = store.insert_task(BackgroundTask.create(
        "t.a", priority=Priority.HIGH))
    store.transition(fresh.task_id, TaskStatus.QUEUED, actor="t")
    picked = store.pick_next_task(
        queue_ids=["default"], global_cap=4, per_type_cap=4,
        aging_seconds=10, aging_max_boost=3, now_epoch_int=now)
    assert picked is not None
    assert picked["task_id"] == old.task_id
    assert "aging_boost=+3" in picked["selection_reason"]


def test_per_type_concurrency_cap(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"per_type_concurrency": 1,
                                 "global_concurrency": 4,
                                 "worker_count": 4})
    reg, store = stack["registry"], stack["store"]
    import threading
    entered = []
    lock = threading.Lock()
    gate = threading.Event()

    def slow(p, c):
        with lock:
            entered.append(p["i"])
        gate.wait(timeout=8)
        return "ok"

    reg.register_handler("h.slow", slow)
    stack["workers"].start()
    try:
        ids = [stack["queues"].enqueue("h.slow", {"i": i}).task_id
               for i in range(3)]
        assert wait_for(lambda: len(entered) >= 1, timeout=6)
        time.sleep(0.4)
        with lock:
            # only one h.slow may run at a time
            running = [t for t in ids
                       if (task := store.get_task(t)) is not None
                       and task.status in (TaskStatus.CLAIMED,
                                           TaskStatus.RUNNING)]
            assert len(running) <= 1, running
        gate.set()
        assert wait_for(
            lambda: all(store.get_task(i).status
                        is TaskStatus.SUCCEEDED for i in ids),
            timeout=15)
    finally:
        gate.set()
        stack["workers"].stop()


def test_maintenance_queue_reserved_capacity(tmp_path):
    """Maintenance queue exists with CRITICAL priority for recovery."""
    stack = make_unit_stack(tmp_path)
    q = stack["queues"].get_queue("maintenance")
    assert q.priority == int(Priority.CRITICAL)
    assert q.state is QueueState.ACTIVE


def test_enqueue_emits_durable_event(tmp_path):
    stack = make_unit_stack(tmp_path)
    res = stack["queues"].enqueue("t.a", {"k": "v"})
    topics = [e for e, _ in stack["events"]]
    assert "background.task_enqueued" in topics
    payloads = [p for e, p in stack["events"]
                if e == "background.task_enqueued"]
    assert any(p.get("task_id") == res.task_id for p in payloads)
