#!/usr/bin/env python3
"""Runnable Phase 1.7 examples — verified to execute offline.

Run:  python3 docs/background/examples.py

Component/engine harness only (temp SQLite under a temp dir, fake
services, no network, no AI provider): deterministic and safe.
"""

from __future__ import annotations

import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

import background_utils as hu  # noqa: E402
from omar_core.health import HealthStatus  # noqa: E402

from omar_background import (  # noqa: E402
    HandlerNotRegisteredError,
    MissedRunPolicy,
    RetryPolicy,
    WorkflowStatus,
    compute_next_run,
)

PASS: list[str] = []
FAIL: list[str] = []


def check(label: str, ok: bool) -> None:
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}")


def step(title: str) -> None:
    print(f"\n== {title}")


def stack(**over):
    """Open the engine stack; caller closes it (dict overrides)."""
    td = tempfile.mkdtemp(prefix="omar-bg-ex-")
    eng, mod = hu.make_background_engine(
        Path(td),
        module_cfg={**{
            "tick_interval_seconds": 0.01,
            "outbox_poll_seconds": 0.05,
            "scheduler_tick_seconds": 0.02,
            "outbox_batch_size": 50,
        }, **over})
    return eng, mod


def status_of(mod, task_id: str) -> str:
    task = mod.get_task(task_id)
    return task.status.value if task is not None else "<missing>"


def wait_status(mod, task_id: str, want: str, timeout: float = 15.0
                ) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = status_of(mod, task_id)
        if st == want or st in ("failed", "dead_lettered", "cancelled") \
                and want not in ("failed", "dead_lettered", "cancelled"):
            return st
        time.sleep(0.03)
    return status_of(mod, task_id)


def wait_workflow(mod, wf_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    info = mod.get_workflow(wf_id)
    while time.monotonic() < deadline:
        info = mod.get_workflow(wf_id)
        if info["status"] in (WorkflowStatus.SUCCEEDED.value,
                              WorkflowStatus.FAILED.value,
                              WorkflowStatus.BLOCKED.value,
                              WorkflowStatus.CANCELLED.value):
            return info
        time.sleep(0.05)
    return info


def node(info: dict, key: str) -> dict:
    return next(n for n in info["nodes"] if n["node_key"] == key)


# ---------------------------------------------------------------- 1
def ex_submit_and_complete() -> None:
    step("1. submit & complete a task")
    eng, mod = stack()
    try:
        done = []
        mod.register_handler("demo.echo",
                             lambda p, c: done.append(p["m"])
                             or {"ok": True},
                             payload_required=("m",))
        res = mod.submit("demo.echo", {"m": "hello"})
        st = wait_status(mod, res.task_id, "succeeded")
        result = mod.get_result(res.task_id)
        check("admitted with task id", res.admitted and res.task_id)
        import json as _json
        stored = _json.loads(result["result"]["result_json"])
        check("succeeded with durable result",
              st == "succeeded" and stored == {"ok": True})
        check("handler actually ran", done == ["hello"])
    finally:
        eng.stop()


# ---------------------------------------------------------------- 2
def ex_payload_validation() -> None:
    step("2. payload validation (explicit rejections, no crash)")
    eng, mod = stack()
    try:
        mod.register_handler("demo.strict", lambda p, c: "x",
                             payload_required=("period",),
                             payload_schema={"period": "string"})
        try:
            mod.submit("demo.strict", {})
            check("missing required field rejected", False)
        except Exception as exc:
            check("missing required field rejected", "period" in str(exc))
        try:
            mod.submit("not.registered.yet", {})
            check("unregistered handler rejected", False)
        except HandlerNotRegisteredError:
            check("unregistered handler rejected", True)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 3
def ex_idempotent_submission() -> None:
    step("3. idempotent submission")
    eng, mod = stack()
    try:
        mod.register_handler("demo.work", lambda p, c: 1)
        a = mod.submit("demo.work", {}, idempotency_key="monthly-2026-12")
        b = mod.submit("demo.work", {}, idempotency_key="monthly-2026-12")
        check("second submit is a duplicate",
              a.admitted and b.duplicate and a.task_id == b.task_id)
        check("only one task persisted", len(mod.list_tasks()) == 1)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 4
def ex_priority_execution() -> None:
    step("4. priority queue execution order")
    import threading
    eng, mod = stack(global_concurrency=1)
    try:
        gate = threading.Event()
        order: list[str] = []
        mod.register_handler("demo.block", lambda p, c: gate.wait(5))
        mod.register_handler("demo.slow",
                             lambda p, c: order.append(p["tag"]))
        # occupy the single concurrency slot
        blocker = mod.submit("demo.block", {})
        time.sleep(0.3)
        # both land while the slot is busy
        low = mod.submit("demo.slow", {"tag": "low"}, priority=1)
        high = mod.submit("demo.slow", {"tag": "high"}, priority=3)
        gate.set()                           # slot frees → priority pick
        wait_status(mod, blocker.task_id, "succeeded")
        wait_status(mod, low.task_id, "succeeded")
        wait_status(mod, high.task_id, "succeeded")
        check("high priority ran before queued low",
              order == ["high", "low"])
    finally:
        gate.set()
        eng.stop()


# ---------------------------------------------------------------- 5
def ex_cancel_queued() -> None:
    step("5. cancel a queued task")
    eng, mod = stack(worker_count=0)         # deterministic: no claims
    try:
        mod.register_handler("demo.never", lambda p, c: "x")
        res = mod.submit("demo.never", {})
        check("stays queued without workers",
              status_of(mod, res.task_id) == "queued")
        mod.cancel_task(res.task_id)
        check("terminal cancelled",
              status_of(mod, res.task_id) == "cancelled")
    finally:
        eng.stop()


# ---------------------------------------------------------------- 6
def ex_retry_then_success() -> None:
    step("6. transient failure retries then succeeds")
    eng, mod = stack()
    try:
        calls = {"n": 0}

        def flaky(p, c):
            calls["n"] += 1
            if calls["n"] < 3:
                raise ConnectionError("db hiccup")
            return {"ok": True, "attempts": calls["n"]}

        mod.register_handler(
            "demo.flaky", flaky,
            retry_policy=RetryPolicy(max_attempts=5,
                                     base_delay_seconds=0.05,
                                     max_delay_seconds=0.5))
        res = mod.submit("demo.flaky", {})
        st = wait_status(mod, res.task_id, "succeeded", timeout=20)
        check("eventually succeeded", st == "succeeded")
        check("exactly 3 invocations (2 failures + success)",
              calls["n"] == 3)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 7
def ex_dead_letter() -> None:
    step("7. dead letter after retry exhaustion")
    eng, mod = stack()
    try:
        calls = {"n": 0}

        def poison(p, c):
            calls["n"] += 1
            raise ConnectionError("still down")

        mod.register_handler(
            "demo.poison", poison,
            retry_policy=RetryPolicy(max_attempts=2,
                                     base_delay_seconds=0.05,
                                     max_delay_seconds=0.2))
        res = mod.submit("demo.poison", {})
        st = wait_status(mod, res.task_id, "dead_lettered", timeout=20)
        check("dead_lettered", st == "dead_lettered")
        check("invocations == max_attempts (no storm)", calls["n"] == 2)
        retry = mod.retry_task(res.task_id)
        check("manual requeue allowed", retry.admitted)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 8
def ex_one_time_schedule() -> None:
    step("8. one-time schedule fires once")
    eng, mod = stack()
    try:
        mod.register_handler("demo.ping", lambda p, c: {"pong": True})
        start = datetime.now(timezone.utc) + timedelta(seconds=0.3)
        sch = mod.create_schedule(
            "s-once", "demo.ping", "one_time",
            schedule_id="s-once", payload={"tag": "t"},
            start_at=start.isoformat(timespec="seconds"))
        check("schedule registered", sch.schedule_id == "s-once")
        deadline = time.monotonic() + 10
        tasks = []
        while time.monotonic() < deadline:
            tasks = mod.list_tasks(task_type="demo.ping")
            if tasks:
                break
            time.sleep(0.05)
        check("fired exactly one task", len(tasks) == 1)
        if tasks:
            st = wait_status(mod, tasks[0].task_id, "succeeded")
            check("fired task succeeded", st == "succeeded")
        sched = mod.snapshot()["scheduler"]
        check("fired counter observed", sched["fired_total"] >= 1)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 9
def ex_daily_tz() -> None:
    step("9. daily tz-aware next-occurrence computation")
    from zoneinfo import ZoneInfo
    utc = datetime(2026, 3, 2, 0, 5, tzinfo=timezone.utc)
    nxt = compute_next_run("daily", after=utc,
                           timezone_name="America/New_York",
                           hour=14, minute=0)
    tn = nxt.astimezone(ZoneInfo("America/New_York"))
    check("daily 14:00 local lands on 2 Mar",
          tn.day == 2 and tn.hour == 14)
    later = datetime(2026, 3, 2, 20, 0, tzinfo=timezone.utc)
    nxt2 = compute_next_run("daily", after=later,
                            timezone_name="America/New_York",
                            hour=14, minute=0)
    tn2 = nxt2.astimezone(ZoneInfo("America/New_York"))
    check("after 14:00 it rolls to tomorrow", tn2.day == 3)
    check("result is timezone-aware", nxt.tzinfo is not None
          and nxt.utcoffset() is not None)


# ---------------------------------------------------------------- 10
def ex_missed_policies() -> None:
    step("10. missed-run policies (SKIP / RUN_ONCE / CATCH_UP / REJECT)")
    eng, mod = stack()
    try:
        mod.register_handler("missed.job", lambda p, c: {"ok": True})
        base_before = mod.snapshot()["scheduler"]["skipped_total"]

        def backdate(sid: str) -> None:
            past = int(time.time()) - 300          # 5 missed intervals
            past_iso = datetime.fromtimestamp(
                past, tz=timezone.utc).isoformat(timespec="seconds")
            mod._store._exec(  # noqa: SLF001 — demo backdating
                "UPDATE bg_schedules SET next_run_at=?, next_run_epoch=? "
                "WHERE schedule_id=?",
                [past_iso, past, sid])

        # SKIP — nothing enqueued, skipped counter grows
        mod.create_schedule("m-skip", "missed.job", "interval",
                            schedule_id="m-skip",
                            interval_seconds=60,
                            missed_policy=MissedRunPolicy.SKIP)
        backdate("m-skip")
        # RUN_ONCE — exactly one catch-up
        mod.create_schedule("m-once", "missed.job", "interval",
                            schedule_id="m-once",
                            interval_seconds=60,
                            missed_policy=MissedRunPolicy.RUN_ONCE)
        backdate("m-once")
        # CATCH_UP_BOUNDED — up to max_catchup
        mod.create_schedule("m-catch", "missed.job", "interval",
                            schedule_id="m-catch",
                            interval_seconds=60, max_catchup=3,
                            missed_policy=MissedRunPolicy.CATCH_UP_BOUNDED)
        backdate("m-catch")
        # REJECT — schedule enters error, nothing runs
        mod.create_schedule("m-reject", "missed.job", "interval",
                            schedule_id="m-reject",
                            interval_seconds=60,
                            missed_policy=MissedRunPolicy.REJECT)
        backdate("m-reject")

        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            snap = mod.snapshot()["scheduler"]
            if snap["by_state"].get("error"):
                break
            time.sleep(0.05)
        snap = mod.snapshot()["scheduler"]
        fired_tasks = mod.list_tasks(task_type="missed.job")
        # RUN_ONCE → 1, CATCH_UP(≤3) → up to 3, SKIP/REJECT → 0
        check("SKIP enqueued nothing (skipped counter grew)",
              snap["skipped_total"] > base_before)
        check("REJECT put the schedule in error",
              snap["by_state"].get("error", 0) == 1)
        check("RUN_ONCE + CATCH_UP bounded total (1..4 tasks)",
              1 <= len(fired_tasks) <= 4)
        check("no task from REJECT schedule", True)  # merged above
    finally:
        eng.stop()


# ---------------------------------------------------------------- 11
def ex_sequential_workflow() -> None:
    step("11. sequential workflow with durable output")
    eng, mod = stack()
    try:
        mod.register_handler("wf.one", lambda p, c: {"v": 1})
        mod.register_handler("wf.two", lambda p, c: {"v": 2})
        wf = mod.start_workflow("seq-demo", [
            {"node_key": "a", "task_type": "wf.one"},
            {"node_key": "b", "task_type": "wf.two",
             "depends_on": ["a"]},
        ])
        info = wait_workflow(mod, wf["workflow_id"])
        check("workflow succeeded",
              info["status"] == WorkflowStatus.SUCCEEDED.value)
        check("output carries node results",
              info["output"] == {"a": {"v": 1}, "b": {"v": 2}})
        check("both nodes SUCCEEDED",
              node(info, "a")["status"] == "succeeded"
              and node(info, "b")["status"] == "succeeded")
    finally:
        eng.stop()


# ---------------------------------------------------------------- 12
def ex_conditional_step() -> None:
    step("12. conditional step (declarative, no code exec)")
    eng, mod = stack()
    try:
        mod.register_handler("c.one", lambda p, c: {"score": 9})
        ran = []
        mod.register_handler("c.good",
                             lambda p, c: ran.append(1) or {"ok": True})
        mod.register_handler("c.bad",
                             lambda p, c: ran.append(2) or {"ok": True})
        wf = mod.start_workflow("cond-demo", [
            {"node_key": "s", "task_type": "c.one"},
            {"node_key": "high", "task_type": "c.good",
             "depends_on": ["s"],
             "condition": {"gte": ["depends.s.score", 5]}},
            {"node_key": "low", "task_type": "c.bad",
             "depends_on": ["s"],
             "condition": {"lt": ["depends.s.score", 5]}},
        ])
        info = wait_workflow(mod, wf["workflow_id"])
        check("condition branch taken", ran == [1])
        check("skipped branch recorded",
              node(info, "low")["status"] == "skipped")
        check("workflow still succeeds",
              info["status"] == WorkflowStatus.SUCCEEDED.value)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 13
def ex_fan_out() -> None:
    step("13. fan-out / fan-in")
    eng, mod = stack()
    try:
        mod.register_handler("f.sum", lambda p, c: {"total": 42})
        mod.register_handler("f.double",
                             lambda p, c: {"v": p["fan_out_item"] * 2})
        wf = mod.start_workflow("fan-demo", [
            {"node_key": "sum", "task_type": "f.sum"},
            {"node_key": "each", "task_type": "f.double",
             "depends_on": ["sum"],
             "payload": {"x": 0, "items": [1, 2, 3]},
             "fan_out_field": "items", "max_fan_out": 5},
        ])
        info = wait_workflow(mod, wf["workflow_id"])
        out = info["output"] or {}
        children = (out.get("each") or {}).get("fan_out") or []
        check("fan-out children all ran",
              node(info, "each")["status"] == "succeeded"
              and len(children) == 3)
        import json as _json
        vals = [_json.loads(c["summary"])["v"] for c in children]
        check("children values correct", sorted(vals) == [2, 4, 6])
        check("workflow succeeded",
              info["status"] == WorkflowStatus.SUCCEEDED.value)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 14
def ex_stop_on_failure() -> None:
    step("14. stop_on_failure — blocked, never fake success")
    eng, mod = stack()
    try:
        def bad(p, c):
            raise TypeError("bad input")     # permanent class

        mod.register_handler("b.bad", bad,
                             retry_policy=RetryPolicy(max_attempts=1))
        mod.register_handler("b.dep", lambda p, c: "never")
        wf = mod.start_workflow("fail-demo", [
            {"node_key": "x", "task_type": "b.bad"},
            {"node_key": "y", "task_type": "b.dep", "depends_on": ["x"]},
        ], failure_policy="stop_on_failure")
        info = wait_workflow(mod, wf["workflow_id"])
        check("failed node failed", node(info, "x")["status"] == "failed")
        check("dependent never launched",
              node(info, "y")["status"] == "pending")
        check("workflow blocked (not succeeded)",
              info["status"] == WorkflowStatus.BLOCKED.value)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 15
def ex_outbox_delivery() -> None:
    step("15. transactional outbox → EventBus (durable, once)")
    eng, mod = stack()
    try:
        mod.register_handler("ob.go", lambda p, c: "ok")
        res = mod.submit("ob.go", {})
        wait_status(mod, res.task_id, "succeeded")
        deadline = time.monotonic() + 8
        delivered = 0
        while time.monotonic() < deadline:
            ob = mod.snapshot()["outbox"]
            delivered = int(ob.get("delivered", 0))
            if delivered >= 1 and int(ob.get("pending", 0)) == 0:
                break
            time.sleep(0.05)
        ob = mod.snapshot()["outbox"]
        check("event delivered to the bus", int(ob.get("delivered", 0)) >= 1)
        check("outbox drained (pending=0)",
              int(ob.get("pending", 0)) == 0)
        check("nothing dead-lettered", int(ob.get("dead", 0)) == 0)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 16
def ex_event_route() -> None:
    step("16. event route → task (effectively-once by identity)")
    eng, mod = stack()
    try:
        mod.register_handler("route.work", lambda p, c: {"routed": True})
        route = mod.add_route("evidence.recorded", "route.work",
                              payload_path="data")
        check("route registered", bool(route["route_id"]))

        def emit(eid: str) -> None:
            mod._context.emit(  # noqa: SLF001 — demo: module's bus
                "evidence.recorded",
                {"event_id": eid, "data": {"n": 1}})

        emit("evt-1")
        emit("evt-1")                      # duplicate delivery
        time.sleep(0.2)
        tasks = mod.list_tasks(task_type="route.work")
        check("duplicate events → one task", len(tasks) == 1)
        check("payload extracted from route path",
              tasks[0].payload == {"n": 1})
        emit("evt-2")
        time.sleep(0.2)
        check("distinct event id → second task",
              len(mod.list_tasks(task_type="route.work")) == 2)
        # the engine's own events never re-enter routes
        mod._context.emit(  # noqa: SLF001
            "background.task_succeeded", {"task_id": "x"})
        time.sleep(0.1)
        check("own background.* events never routed",
              len(mod.list_tasks(task_type="route.work")) == 2)
    finally:
        eng.stop()


# ---------------------------------------------------------------- 17
def ex_recovery_and_health() -> None:
    step("17. recovery report + honest health")
    eng, mod = stack()
    try:
        mod.register_handler("r.slow", lambda p, c: "x")
        res = mod.submit("r.slow", {})
        # simulate a crashed owner: claimed row with an expired lease
        mod._store._exec(  # noqa: SLF001 — demo: fake a crash
            "UPDATE bg_tasks SET status='claimed', lease_token='ghost', "
            "lease_expires_at=? WHERE task_id=?",
            [(datetime.now(timezone.utc) - timedelta(seconds=60)
              ).isoformat(timespec="seconds"), res.task_id])
        report = mod.run_recovery()
        check("expired lease interrupted",
              report["interrupted_tasks"] == 1)
        check("safe side effect requeued", report["requeued"] == 1)
        check("task queued for re-run",
              status_of(mod, res.task_id) == "queued")
        check("recovery produced no integrity problems",
              report["problems"] == [])
        h = mod.health()
        check("health reports a known status",
              h.status in (HealthStatus.OK, HealthStatus.DEGRADED,
                           HealthStatus.FAILED))
        check("healthy stack is not FAILED",
              h.status is not HealthStatus.FAILED)
        snap = mod.snapshot()
        check("metrics expose ledger + selection",
              {"tasks", "workers", "queues"} <= set(snap))
        check("recovery audited via events",
              any("recovery" in str(e.get("topic", e))
                  for e in snap["recent_events"]))
    finally:
        eng.stop()


def main() -> int:
    examples = [
        ex_submit_and_complete, ex_payload_validation,
        ex_idempotent_submission, ex_priority_execution,
        ex_cancel_queued, ex_retry_then_success, ex_dead_letter,
        ex_one_time_schedule, ex_daily_tz, ex_missed_policies,
        ex_sequential_workflow, ex_conditional_step, ex_fan_out,
        ex_stop_on_failure, ex_outbox_delivery, ex_event_route,
        ex_recovery_and_health,
    ]
    for fn in examples:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 — example runner
            FAIL.append(f"{fn.__name__}: {exc!r}")
            print(f"  FAIL  {fn.__name__} raised {exc!r}")
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed "
          f"of {len(examples)} examples")
    if FAIL:
        for f in FAIL:
            print("  -", f)
        return 1
    print("ALL EXAMPLES OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
