"""Phase 1.7 — WorkflowEngine: DAG validation, execution modes,
failure policies, fan-out/fan-in, recovery without re-runs."""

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
    FailurePolicy,
    NodeStatus,
    TaskStatus,
    WorkflowStatus,
    detect_cycle,
    topological_depth,
)
from omar_background.errors import (  # noqa: E402
    HandlerNotRegisteredError,
    WorkflowCycleError,
    WorkflowError,
    WorkflowLimitError,
    WorkflowNotFoundError,
)


def _wf_stack(tmp_path, **cfg):
    stack = make_unit_stack(tmp_path, cfg=cfg)
    reg = stack["registry"]
    reg.register_handler("wf.a", lambda p, c: {"step": "a"})
    reg.register_handler("wf.b", lambda p, c: {"step": "b"})
    reg.register_handler("wf.c", lambda p, c: {"step": "c"})
    def failing(p, c):
        raise ValueError("step exploded")
    reg.register_handler("wf.fail", failing)
    reg.register_handler("wf.compensate", lambda p, c:
                         {"compensated": p.get("compensating")})
    stack["scheduler"].set_notify(stack["workers"].notify)
    return stack


# ---------------------------------------------------------------------------
# graph validation
# ---------------------------------------------------------------------------

def test_detect_cycle_direct_and_indirect():
    assert detect_cycle([
        {"node_key": "a", "depends_on": ["b"]},
        {"node_key": "b", "depends_on": ["a"]},
    ]) != []
    assert detect_cycle([
        {"node_key": "a", "depends_on": ["b"]},
        {"node_key": "b", "depends_on": ["c"]},
        {"node_key": "c", "depends_on": ["a"]},
    ]) != []
    assert detect_cycle([
        {"node_key": "a", "depends_on": []},
        {"node_key": "b", "depends_on": ["a"]},
        {"node_key": "c", "depends_on": ["b"]},
    ]) == []


def test_self_cycle_detected():
    assert detect_cycle([{"node_key": "a",
                          "depends_on": ["a"]}]) != []


def test_topological_depth():
    assert topological_depth([]) == 0
    assert topological_depth([
        {"node_key": "a", "depends_on": []},
        {"node_key": "b", "depends_on": ["a"]},
        {"node_key": "c", "depends_on": ["b"]},
    ]) == 3


def test_start_rejects_cycle(tmp_path):
    stack = _wf_stack(tmp_path)
    with pytest.raises(WorkflowCycleError):
        stack["workflows"].start("bad", [
            {"node_key": "a", "task_type": "wf.a",
             "depends_on": ["b"]},
            {"node_key": "b", "task_type": "wf.b",
             "depends_on": ["a"]},
        ])


def test_start_rejects_unknown_dependency(tmp_path):
    stack = _wf_stack(tmp_path)
    with pytest.raises(WorkflowError):
        stack["workflows"].start("bad", [
            {"node_key": "a", "task_type": "wf.a",
             "depends_on": ["ghost"]},
        ])


def test_start_rejects_duplicate_keys(tmp_path):
    stack = _wf_stack(tmp_path)
    with pytest.raises(WorkflowError):
        stack["workflows"].start("bad", [
            {"node_key": "a", "task_type": "wf.a"},
            {"node_key": "a", "task_type": "wf.b"},
        ])


def test_node_limit_enforced(tmp_path):
    stack = _wf_stack(tmp_path, max_workflow_nodes=3)
    nodes = [{"node_key": f"n{i}", "task_type": "wf.a"}
             for i in range(4)]
    with pytest.raises(WorkflowLimitError):
        stack["workflows"].start("big", nodes)


def test_depth_limit_enforced(tmp_path):
    stack = _wf_stack(tmp_path, max_workflow_depth=3)
    nodes = []
    for i in range(5):
        nodes.append({"node_key": f"n{i}", "task_type": "wf.a",
                      "depends_on": ([f"n{i-1}"] if i else [])})
    with pytest.raises(WorkflowLimitError):
        stack["workflows"].start("deep", nodes)


def test_fan_out_limit_enforced(tmp_path):
    stack = _wf_stack(tmp_path, max_fan_out=4)
    nodes = [{"node_key": "fan", "task_type": "wf.a",
              "fan_out_field": "input.items", "max_fan_out": 9}]
    with pytest.raises(WorkflowLimitError):
        stack["workflows"].start("fan", nodes,
                                 input={"items": [1, 2, 3]})


# ---------------------------------------------------------------------------
# sequential execution
# ---------------------------------------------------------------------------

def test_sequential_workflow_runs_in_order(tmp_path):
    stack = _wf_stack(tmp_path)
    order: list[str] = []
    stack["registry"].register_handler(
        "wf.order", lambda p, c: order.append(p.get("tag")) or
        {"tag": p.get("tag")})
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("seq", [
            {"node_key": "one", "task_type": "wf.order",
             "payload": {"tag": "1"}},
            {"node_key": "two", "task_type": "wf.order",
             "payload": {"tag": "2"}, "depends_on": ["one"]},
            {"node_key": "three", "task_type": "wf.order",
             "payload": {"tag": "3"}, "depends_on": ["two"]},
        ])
        wid = wf["workflow_id"]
        assert wait_for(
            lambda: stack["workflows"].get(wid)["status"]
            == WorkflowStatus.SUCCEEDED.value, timeout=15)
        assert order == ["1", "2", "3"]
        final = stack["workflows"].get(wid)
        assert final["output"] is not None
        assert all(n["status"] == NodeStatus.SUCCEEDED.value
                   for n in final["nodes"])
    finally:
        stack["workers"].stop()


def test_parallel_steps_run_concurrently(tmp_path):
    stack = _wf_stack(tmp_path, global_concurrency=4,
                      worker_count=4)
    active = []
    max_active = []
    lock = threading.Lock()

    def par(p, c):
        with lock:
            active.append(1)
            max_active.append(len(active))
        time.sleep(0.4)
        with lock:
            active.pop()
        return {"ok": True}

    stack["registry"].register_handler("wf.par", par)
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("par", [
            {"node_key": "root", "task_type": "wf.a"},
            {"node_key": "p1", "task_type": "wf.par",
             "depends_on": ["root"]},
            {"node_key": "p2", "task_type": "wf.par",
             "depends_on": ["root"]},
            {"node_key": "p3", "task_type": "wf.par",
             "depends_on": ["root"]},
        ])
        wid = wf["workflow_id"]
        assert wait_for(
            lambda: stack["workflows"].get(wid)["status"]
            == WorkflowStatus.SUCCEEDED.value, timeout=20)
        assert max(max_active) >= 2, "steps did not overlap"
    finally:
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# conditions
# ---------------------------------------------------------------------------

def test_conditional_node_skipped_when_false(tmp_path):
    stack = _wf_stack(tmp_path)
    ran: list[str] = []
    stack["registry"].register_handler(
        "wf.maybe", lambda p, c: ran.append("yes") or {"y": 1})
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("cond", [
            {"node_key": "root", "task_type": "wf.a"},
            {"node_key": "maybe", "task_type": "wf.maybe",
             "depends_on": ["root"],
             "condition": {"eq": ["input.trigger", True]}},
        ], input={"trigger": False})
        wid = wf["workflow_id"]
        assert wait_for(
            lambda: stack["workflows"].get(wid)["status"]
            in (WorkflowStatus.SUCCEEDED.value,
                WorkflowStatus.FAILED.value), timeout=15)
        final = stack["workflows"].get(wid)
        node = next(n for n in final["nodes"]
                    if n["node_key"] == "maybe")
        assert node["status"] == NodeStatus.SKIPPED.value
        assert ran == []
        assert final["status"] == WorkflowStatus.SUCCEEDED.value
    finally:
        stack["workers"].stop()


def test_condition_on_dependency_result(tmp_path):
    stack = _wf_stack(tmp_path)
    ran: list[str] = []
    stack["registry"].register_handler(
        "wf.check", lambda p, c: ran.append("check") or
        {"score": 9})
    stack["registry"].register_handler(
        "wf.act", lambda p, c: ran.append("act") or {"done": 1})
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("cond2", [
            {"node_key": "score", "task_type": "wf.check"},
            {"node_key": "act", "task_type": "wf.act",
             "depends_on": ["score"],
             "condition": {"gte": ["depends.score.score", 5]}},
        ])
        wid = wf["workflow_id"]
        assert wait_for(
            lambda: stack["workflows"].get(wid)["status"]
            == WorkflowStatus.SUCCEEDED.value, timeout=15)
        assert "act" in ran
    finally:
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# failure policies
# ---------------------------------------------------------------------------

def _wait_terminal(stack, wid, timeout=15):
    assert wait_for(
        lambda: stack["workflows"].get(wid)["status"] in (
            WorkflowStatus.SUCCEEDED.value,
            WorkflowStatus.FAILED.value,
            WorkflowStatus.BLOCKED.value,
            WorkflowStatus.CANCELLED.value,
            WorkflowStatus.COMPENSATING.value), timeout=timeout)
    return stack["workflows"].get(wid)


def test_stop_on_failure_blocks_workflow(tmp_path):
    stack = _wf_stack(tmp_path)
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("sof", [
            {"node_key": "boom", "task_type": "wf.fail"},
            {"node_key": "next", "task_type": "wf.a",
             "depends_on": ["boom"]},
        ], failure_policy=FailurePolicy.STOP_ON_FAILURE)
        wid = wf["workflow_id"]
        final = _wait_terminal(stack, wid)
        assert final["status"] == WorkflowStatus.BLOCKED.value
        boom = next(n for n in final["nodes"]
                    if n["node_key"] == "boom")
        nxt = next(n for n in final["nodes"]
                   if n["node_key"] == "next")
        assert boom["status"] == NodeStatus.FAILED.value
        assert nxt["status"] == NodeStatus.PENDING.value  # never ran
    finally:
        stack["workers"].stop()


def final_nodes(final):
    return final["nodes"]


def test_continue_independent_runs_siblings(tmp_path):
    stack = _wf_stack(tmp_path)
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("ci", [
            {"node_key": "root", "task_type": "wf.a"},
            {"node_key": "bad", "task_type": "wf.fail",
             "depends_on": ["root"]},
            {"node_key": "good", "task_type": "wf.b",
             "depends_on": ["root"]},
        ], failure_policy=FailurePolicy.CONTINUE_INDEPENDENT)
        wid = wf["workflow_id"]
        final = _wait_terminal(stack, wid)
        good = next(n for n in final["nodes"]
                    if n["node_key"] == "good")
        bad = next(n for n in final["nodes"]
                   if n["node_key"] == "bad")
        assert good["status"] == NodeStatus.SUCCEEDED.value
        assert bad["status"] == NodeStatus.FAILED.value
        assert final["status"] == WorkflowStatus.FAILED.value
    finally:
        stack["workers"].stop()


def test_retry_failed_step_policy_recovers(tmp_path):
    stack = _wf_stack(tmp_path)
    calls = {"n": 0}
    def flaky(p, c):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("first try fails")
        return {"ok": True, "attempt": calls["n"]}
    stack["registry"].register_handler("wf.flaky", flaky,
                                       retry_policy=_fast_retry())
    stack["workers"].start()
    stack["scheduler"].start()
    try:
        wf = stack["workflows"].start("rf", [
            {"node_key": "root", "task_type": "wf.flaky"},
            {"node_key": "after", "task_type": "wf.b",
             "depends_on": ["root"]},
        ], failure_policy=FailurePolicy.RETRY_FAILED_STEP)
        wid = wf["workflow_id"]
        final = _wait_terminal(stack, wid, timeout=25)
        # task-level retry recovered the step → workflow succeeds
        assert final["status"] == WorkflowStatus.SUCCEEDED.value
        assert calls["n"] >= 2
    finally:
        stack["scheduler"].stop()
        stack["workers"].stop()


def _fast_retry():
    from omar_background import RetryPolicy
    return RetryPolicy(max_attempts=3, base_delay_seconds=0.05,
                       max_delay_seconds=0.2, jitter=0.0)


def test_compensation_required_enqueues_compensations(tmp_path):
    stack = _wf_stack(tmp_path)
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("comp", [
            {"node_key": "first", "task_type": "wf.a",
             "compensation_type": "wf.compensate"},
            {"node_key": "second", "task_type": "wf.fail",
             "depends_on": ["first"],
             "compensation_type": "wf.compensate"},
        ], failure_policy=FailurePolicy.COMPENSATION_REQUIRED)
        wid = wf["workflow_id"]
        final = _wait_terminal(stack, wid)
        assert final["status"] in (
            WorkflowStatus.BLOCKED.value,
            WorkflowStatus.COMPENSATING.value)
        # compensation task for the completed step was enqueued
        comp_tasks = stack["store"].list_tasks(
            task_type="wf.compensate")
        assert comp_tasks, "no compensation task enqueued"
        assert any("first" in str(t.payload) or
                   t.payload.get("compensating") == "first"
                   for t in comp_tasks)
        # audited
        audits = stack["store"].list_audit(
            action="workflow.compensation_enqueued")
        assert audits
    finally:
        stack["workers"].stop()


def test_manual_intervention_blocks(tmp_path):
    stack = _wf_stack(tmp_path)
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("mi", [
            {"node_key": "boom", "task_type": "wf.fail"},
        ], failure_policy=FailurePolicy.MANUAL_INTERVENTION)
        wid = wf["workflow_id"]
        final = _wait_terminal(stack, wid)
        assert final["status"] == WorkflowStatus.BLOCKED.value
        assert "manual" in (final["error"] or "")
    finally:
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# fan-out / fan-in
# ---------------------------------------------------------------------------

def test_fan_out_bounded_parallel_children(tmp_path):
    stack = _wf_stack(tmp_path, global_concurrency=4,
                      worker_count=4, max_fan_out=10)
    stack["registry"].register_handler(
        "wf.item", lambda p, c: {"item": p.get("fan_out_item")})
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("fanout", [
            {"node_key": "fan", "task_type": "wf.item",
             "fan_out_field": "input.items", "max_fan_out": 8},
        ], input={"items": list(range(5))})
        wid = wf["workflow_id"]
        final = _wait_terminal(stack, wid, timeout=20)
        children = stack["store"].list_tasks(workflow_id=wid)
        assert len(children) == 5
        assert all((t.execution_metadata or {}).get("fan_out_parent")
                   for t in children)
        assert final["status"] == WorkflowStatus.SUCCEEDED.value
        fan_node = final["nodes"][0]
        assert fan_node["status"] == NodeStatus.SUCCEEDED.value
        import json as _json
        # result aggregated
        assert fan_node["result"] is not None
    finally:
        stack["workers"].stop()


def test_fan_in_waits_for_all_dependencies(tmp_path):
    stack = _wf_stack(tmp_path, global_concurrency=2,
                      worker_count=2)
    done: list[str] = []
    stack["registry"].register_handler(
        "wf.mark", lambda p, c: done.append(p["m"]) or {"m": p["m"]})
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("fanin", [
            {"node_key": "m1", "task_type": "wf.mark",
             "payload": {"m": "1"}},
            {"node_key": "m2", "task_type": "wf.mark",
             "payload": {"m": "2"}},
            {"node_key": "join", "task_type": "wf.c",
             "depends_on": ["m1", "m2"]},
        ])
        wid = wf["workflow_id"]
        final = _wait_terminal(stack, wid, timeout=20)
        assert final["status"] == WorkflowStatus.SUCCEEDED.value
        assert set(done) == {"1", "2"}
        join = next(n for n in final["nodes"]
                    if n["node_key"] == "join")
        assert join["status"] == NodeStatus.SUCCEEDED.value
    finally:
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# recovery — completed steps never re-run
# ---------------------------------------------------------------------------

def test_recovery_does_not_rerun_completed_steps(tmp_path):
    stack = _wf_stack(tmp_path)
    ran: list[str] = []
    stack["registry"].register_handler(
        "wf.track", lambda p, c: ran.append(p["tag"]) or
        {"tag": p["tag"]})
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("rec", [
            {"node_key": "one", "task_type": "wf.track",
             "payload": {"tag": "1"}},
            {"node_key": "two", "task_type": "wf.track",
             "payload": {"tag": "2"}, "depends_on": ["one"]},
        ])
        wid = wf["workflow_id"]
        assert wait_for(
            lambda: stack["workflows"].get(wid)["status"]
            == WorkflowStatus.SUCCEEDED.value, timeout=15)
        first_run = list(ran)
        # simulate crash-after-complete: flip back to RUNNING and
        # recover — completed steps must NOT re-execute
        row = stack["store"].get_workflow_row(wid)
        stack["store"].upsert_workflow({
            **{k: v for k, v in row.items()
               if k not in ("namespace", "version")},
            "status": WorkflowStatus.RUNNING.value,
            "completed_at": None,
            "version": int(row.get("version", 1)) + 1})
        stats = stack["workflows"].recover()
        assert stats["checked"] >= 1
        assert ran == first_run, "completed steps re-ran!"
        assert wait_for(
            lambda: stack["workflows"].get(wid)["status"]
            == WorkflowStatus.SUCCEEDED.value, timeout=10)
        # tasks remain terminal
        tasks = stack["store"].list_tasks(workflow_id=wid)
        assert all(t.status is TaskStatus.SUCCEEDED for t in tasks)
    finally:
        stack["workers"].stop()


def test_recovery_relaunches_stuck_ready_nodes(tmp_path):
    stack = _wf_stack(tmp_path)
    stack["workers"].start()
    try:
        wf = stack["workflows"].start("rec2", [
            {"node_key": "one", "task_type": "wf.a"},
            {"node_key": "two", "task_type": "wf.b",
             "depends_on": ["one"]},
        ])
        wid = wf["workflow_id"]
        assert wait_for(
            lambda: stack["workflows"].get(wid)["status"]
            == WorkflowStatus.SUCCEEDED.value, timeout=15)
        # mark second node ready to simulate a crash mid-advance
        nodes = stack["store"].nodes_of(wid)
        two = next(n for n in nodes if n["node_key"] == "two")
        stack["store"].update_node(two["node_id"], {
            "status": NodeStatus.READY.value})
        stack["store"].upsert_workflow({
            **{k: v for k, v in stack["store"].get_workflow_row(
                wid).items() if k not in ("namespace", "version")},
            "status": WorkflowStatus.RUNNING.value,
            "completed_at": None})
        stats = stack["workflows"].recover()
        assert stats["checked"] >= 1
        # workflow converges again (idempotent enqueue prevents
        # duplicate task rows for the same node)
        assert wait_for(
            lambda: stack["workflows"].get(wid)["status"] in (
                WorkflowStatus.SUCCEEDED.value,
                WorkflowStatus.FAILED.value,
                WorkflowStatus.BLOCKED.value), timeout=15)
        tasks = stack["store"].list_tasks(workflow_id=wid)
        keys = [t.idempotency_key for t in tasks
                if t.idempotency_key]
        assert len(keys) == len(set(keys)), "duplicate step tasks"
    finally:
        stack["workers"].stop()


def test_unknown_workflow_raises(tmp_path):
    stack = _wf_stack(tmp_path)
    with pytest.raises(WorkflowNotFoundError):
        stack["workflows"].get("wfx-nope")
    with pytest.raises(WorkflowNotFoundError):
        stack["workflows"].cancel("wfx-nope")


def test_module_facade_requires_registered_node_types(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        with pytest.raises(HandlerNotRegisteredError):
            mod.start_workflow("x", [
                {"node_key": "a", "task_type": "ghost.type"}])
        mod.register_handler("ok.t", lambda p, c: "ok")
        wf = mod.start_workflow("ok", [
            {"node_key": "a", "task_type": "ok.t"}])
        assert wf["workflow_id"]
    finally:
        engine.stop()
