"""Phase 1.7 — task model: 14 states, transitions, registry, results."""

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
    wait_task,
    wait_for,
)

from omar_background import (  # noqa: E402
    ACTIVE_STATUSES,
    TERMINAL_STATUSES,
    VALID_TRANSITIONS,
    BackgroundTask,
    CancelToken,
    InvalidTransitionError,
    Priority,
    RetryPolicy,
    SideEffect,
    TaskStatus,
    TimeoutPolicy,
    check_transition,
    validate_payload,
)
from omar_background.errors import (  # noqa: E402
    HandlerNotRegisteredError,
    TaskValidationError,
)
from omar_background.registry import TaskHandlerSpec, TaskRegistry  # noqa: E402
from omar_background.types import FailureCategory  # noqa: E402


# ---------------------------------------------------------------------------
# state machine — all 14 states exist and transitions validate
# ---------------------------------------------------------------------------

def test_all_fourteen_states_exist():
    expected = {
        "created", "queued", "scheduled", "claimed", "running",
        "retry_wait", "succeeded", "failed", "cancel_requested",
        "cancelled", "timed_out", "dead_lettered", "interrupted",
        "recovery_pending",
    }
    assert {s.value for s in TaskStatus} == expected
    assert len(TaskStatus) == 14


def test_every_state_has_transition_entry():
    for st in TaskStatus:
        assert st in VALID_TRANSITIONS, st


def test_terminal_states_have_no_forwards():
    for st in (TaskStatus.SUCCEEDED, TaskStatus.CANCELLED):
        assert VALID_TRANSITIONS[st] == frozenset()


def test_valid_transition_chain_happy_path():
    chain = [
        (TaskStatus.CREATED, TaskStatus.QUEUED),
        (TaskStatus.QUEUED, TaskStatus.CLAIMED),
        (TaskStatus.CLAIMED, TaskStatus.RUNNING),
        (TaskStatus.RUNNING, TaskStatus.SUCCEEDED),
    ]
    for old, new in chain:
        assert check_transition(old, new) is new


def test_invalid_transitions_raise():
    invalid = [
        (TaskStatus.CREATED, TaskStatus.RUNNING),     # must queue/claim
        (TaskStatus.QUEUED, TaskStatus.SUCCEEDED),    # skip execution
        (TaskStatus.SUCCEEDED, TaskStatus.RUNNING),   # terminal
        (TaskStatus.SUCCEEDED, TaskStatus.CANCELLED),
        (TaskStatus.CANCELLED, TaskStatus.QUEUED),
        (TaskStatus.DEAD_LETTERED, TaskStatus.RUNNING),
        (TaskStatus.RUNNING, TaskStatus.QUEUED),      # back to queue
    ]
    for old, new in invalid:
        with pytest.raises(InvalidTransitionError) as ei:
            check_transition(old, new)
        assert ei.value.context["from"] == old.value
        assert ei.value.context["to"] == new.value


def test_retry_wait_and_recovery_paths_valid():
    ok = [
        (TaskStatus.RUNNING, TaskStatus.RETRY_WAIT),
        (TaskStatus.RETRY_WAIT, TaskStatus.QUEUED),
        (TaskStatus.RETRY_WAIT, TaskStatus.DEAD_LETTERED),
        (TaskStatus.RUNNING, TaskStatus.TIMED_OUT),
        (TaskStatus.CLAIMED, TaskStatus.INTERRUPTED),
        (TaskStatus.INTERRUPTED, TaskStatus.RECOVERY_PENDING),
        (TaskStatus.RECOVERY_PENDING, TaskStatus.QUEUED),
        (TaskStatus.QUEUED, TaskStatus.CANCEL_REQUESTED),
        (TaskStatus.CANCEL_REQUESTED, TaskStatus.CANCELLED),
        (TaskStatus.FAILED, TaskStatus.QUEUED),       # manual retry
        (TaskStatus.TIMED_OUT, TaskStatus.QUEUED),
        (TaskStatus.DEAD_LETTERED, TaskStatus.QUEUED),
    ]
    for old, new in ok:
        assert check_transition(old, new) is new


def test_same_state_is_noop():
    assert check_transition(TaskStatus.RUNNING,
                            TaskStatus.RUNNING) is TaskStatus.RUNNING


def test_status_coerce_rejects_unknown():
    with pytest.raises(TaskValidationError):
        TaskStatus.coerce("banana")


def test_priority_coerce():
    assert Priority.coerce("3") is Priority.HIGH
    assert Priority.coerce(Priority.LOW) is Priority.LOW
    with pytest.raises(TaskValidationError):
        Priority.coerce(99)


# ---------------------------------------------------------------------------
# task creation / validation
# ---------------------------------------------------------------------------

def test_task_create_defaults_and_hash_id():
    t = BackgroundTask.create("demo.work")
    assert t.status is TaskStatus.CREATED
    assert t.task_id.startswith("tsk-")
    assert t.priority is Priority.NORMAL
    assert t.max_attempts == 3


def test_task_create_rejects_empty_type():
    with pytest.raises(TaskValidationError):
        BackgroundTask.create("")
    with pytest.raises(TaskValidationError):
        BackgroundTask.create("x" * 200)


def test_scheduled_task_starts_scheduled():
    t = BackgroundTask.create("demo.work", scheduled_at=
                              "2026-12-18T10:00:00+00:00")
    assert t.status is TaskStatus.SCHEDULED


def test_validate_payload_json_only():
    assert validate_payload(None, max_bytes=100) == {}
    assert validate_payload({"a": 1}, max_bytes=100) == {"a": 1}
    with pytest.raises(TaskValidationError):
        validate_payload(["not", "an", "object"], max_bytes=100)
    with pytest.raises(TaskValidationError):
        validate_payload({"big": "x" * 1000}, max_bytes=100)


def test_cancel_token_cooperative():
    tok = CancelToken.create()
    assert not tok.cancelled
    tok.raise_if_cancelled()   # no raise
    tok.cancel()
    assert tok.cancelled
    from omar_background.errors import CancellationError
    with pytest.raises(CancellationError):
        tok.raise_if_cancelled()


def test_retry_policy_backoff_bounded_with_jitter():
    rp = RetryPolicy(max_attempts=5, base_delay_seconds=1.0,
                     max_delay_seconds=8.0, jitter=0.5)
    d1 = rp.delay_for(1, random_fn=lambda: 0.5)
    assert 0.5 <= d1 <= 1.5
    d10 = rp.delay_for(10, random_fn=lambda: 0.5)
    assert d10 <= 8.0 * 1.5          # capped + jitter bound
    assert rp.is_retryable(FailureCategory.TRANSIENT)
    assert not rp.is_retryable(FailureCategory.VALIDATION)
    with pytest.raises(TaskValidationError):
        RetryPolicy(max_attempts=0)


def test_timeout_policy_validation():
    TimeoutPolicy(execution_seconds=5.0, queue_wait_seconds=1.0)
    with pytest.raises(TaskValidationError):
        TimeoutPolicy(execution_seconds=-1)


def test_active_and_terminal_sets_disjoint():
    assert not (set(ACTIVE_STATUSES) & set(
        s.value for s in TERMINAL_STATUSES))


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------

def test_registry_register_and_get():
    reg = TaskRegistry()
    spec = reg.register_handler("a.b", lambda p, c: None,
                                version="2",
                                description="demo")
    assert reg.has("a.b")
    assert reg.get("a.b").version == "2"
    assert reg.get("a.b", "2") is spec
    assert reg.types() == ["a.b"]


def test_registry_rejects_bad_handlers():
    reg = TaskRegistry()
    with pytest.raises(TaskValidationError):
        reg.register_handler("bad.one", "not-callable")  # type: ignore[arg-type]
    with pytest.raises(TaskValidationError):
        reg.register_handler("bad.two", lambda p: None)  # 1 arg only
    with pytest.raises(TaskValidationError):
        reg.register_handler(
            "bad.three", lambda p, c: None,
            payload_schema={"x": "nonsense-type"})


def test_registry_duplicate_rejected_and_missing_raises():
    reg = TaskRegistry()
    reg.register_handler("dup.x", lambda p, c: None)
    from omar_background.errors import HandlerAlreadyRegisteredError
    with pytest.raises(HandlerAlreadyRegisteredError):
        reg.register_handler("dup.x", lambda p, c: None)
    with pytest.raises(HandlerNotRegisteredError):
        reg.get("missing.y")


def test_registry_payload_validation():
    reg = TaskRegistry()
    reg.register_handler(
        "v.num", lambda p, c: None,
        payload_schema={"n": "integer", "s": "string"},
        payload_required=("n",))
    assert reg.validate_payload("v.num", {"n": 1, "s": "x"}) == {
        "n": 1, "s": "x"}
    with pytest.raises(TaskValidationError):
        reg.validate_payload("v.num", {"s": "x"})       # missing n
    with pytest.raises(TaskValidationError):
        reg.validate_payload("v.num", {"n": "one"})     # wrong type
    with pytest.raises(TaskValidationError):
        reg.validate_payload("v.num", {"n": 1}, max_bytes=5)


def test_registry_unregister_falls_back_to_other_version():
    reg = TaskRegistry()
    reg.register_handler("u.t", lambda p, c: 1, version="1")
    reg.register_handler("u.t", lambda p, c: 2, version="2")
    assert reg.get("u.t").version == "2"
    assert reg.unregister("u.t", "2") is True
    assert reg.get("u.t").version == "1"
    assert reg.unregister("u.t", "1") is True
    assert not reg.has("u.t")


def test_handler_spec_status_shape():
    reg = TaskRegistry()
    reg.register_handler("s.a", lambda p, c: None,
                         side_effect=SideEffect.PURE,
                         description="pure fn")
    st = reg.status()
    assert st["handlers_registered"] == 1
    assert st["detail"][0]["side_effect"] == "pure"


# ---------------------------------------------------------------------------
# results & transitions persistence (component stack)
# ---------------------------------------------------------------------------

def test_result_recorded_durably_before_success(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]
    reg.register_handler("r.ok", lambda p, c: {"value": 7})
    stack["workers"].start()
    try:
        res = stack["queues"].enqueue("r.ok", {})
        task = wait_for(
            lambda: (t := store.get_task(res.task_id)) is not None
            and t.status is TaskStatus.SUCCEEDED, timeout=10) \
            and store.get_task(res.task_id)
        assert task.status is TaskStatus.SUCCEEDED
        assert task.completed_at is not None
        row = store.get_result(res.task_id)
        assert row is not None and '"value": 7' in row["result_json"]
        # transitions ledger records the full journey
        trs = store.transitions_of(res.task_id)
        pairs = [(t["from_status"], t["to_status"]) for t in trs]
        assert ("created", "queued") in pairs
        assert ("queued", "claimed") in pairs
        assert ("claimed", "running") in pairs
        assert ("running", "succeeded") in pairs
        # attempt recorded with outcome
        attempts = store.attempts_of(res.task_id)
        assert attempts and attempts[0]["outcome"] == "succeeded"
    finally:
        stack["workers"].stop()


def test_large_result_stored_as_reference(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"max_result_inline_bytes": 64})
    reg, store = stack["registry"], stack["store"]
    reg.register_handler("r.big", lambda p, c: {"blob": "y" * 500})
    stack["workers"].start()
    try:
        res = stack["queues"].enqueue("r.big", {})
        assert wait_for(
            lambda: (t := store.get_task(res.task_id)) is not None
            and t.status is TaskStatus.SUCCEEDED, timeout=10)
        task = store.get_task(res.task_id)
        assert task.result_ref is not None          # reference, not blob
        row = store.get_result(res.task_id)
        assert row["result_json"] is None           # inline not used
        assert row["size_bytes"] > 64
    finally:
        stack["workers"].stop()


def test_failure_recorded_with_category(tmp_path):
    stack = make_unit_stack(tmp_path)
    reg, store = stack["registry"], stack["store"]

    def boom(p, c):
        raise ValueError("kaput")

    reg.register_handler("r.boom", boom,
                         retry_policy=RetryPolicy(max_attempts=1))
    stack["workers"].start()
    try:
        res = stack["queues"].enqueue("r.boom", {})
        assert wait_for(
            lambda: (t := store.get_task(res.task_id)) is not None
            and t.status in (TaskStatus.FAILED,
                             TaskStatus.DEAD_LETTERED), timeout=10)
        task = store.get_task(res.task_id)
        assert task.status is TaskStatus.FAILED
        assert task.error_category == "permanent"   # TypeError→permanent
        assert "kaput" in (task.error_message or "")
        attempts = store.attempts_of(res.task_id)
        assert attempts[0]["outcome"] == "failed"
        assert attempts[0]["error_category"] == "permanent"
    finally:
        stack["workers"].stop()
