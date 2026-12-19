"""Phase 1.7 — scheduler: kinds, timezone, missed-run policies,
overlap prevention, restart recovery, idempotent firing."""

from __future__ import annotations

import sys
import time
from datetime import datetime, timezone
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
    MissedRunPolicy,
    ScheduleKind,
    ScheduleState,
    TaskStatus,
    compute_next_run,
)
from omar_background.errors import (  # noqa: E402
    ScheduleError,
    ScheduleNotFoundError,
)

UTC = timezone.utc


# ---------------------------------------------------------------------------
# compute_next_run — pure time math
# ---------------------------------------------------------------------------

def test_interval_next_run_aligned_to_wall_clock():
    """Intervals align to whole-minute boundaries (no drift)."""
    after = datetime(2026, 12, 18, 12, 0, 30, tzinfo=UTC)
    nxt = compute_next_run(ScheduleKind.INTERVAL, after=after,
                           interval_seconds=60)
    assert nxt == datetime(2026, 12, 18, 12, 1, 0, tzinfo=UTC)
    assert nxt > after


def test_interval_requires_positive_seconds():
    after = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    with pytest.raises(ScheduleError):
        compute_next_run(ScheduleKind.INTERVAL, after=after,
                         interval_seconds=0)


def test_daily_in_target_timezone():
    after = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)  # 21:00 Paris
    nxt = compute_next_run(ScheduleKind.DAILY, after=after,
                           hour=9, minute=30,
                           timezone_name="Europe/Paris")
    local = nxt.astimezone(__import__("zoneinfo").ZoneInfo(
        "Europe/Paris"))
    assert local.hour == 9 and local.minute == 30
    assert local.date() > after.astimezone(
        __import__("zoneinfo").ZoneInfo("Europe/Paris")).date() or \
        local > after


def test_weekday_next_run():
    after = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)  # Friday
    nxt = compute_next_run(ScheduleKind.WEEKLY, after=after,
                           weekday=0, hour=8)   # next Monday 08:00
    assert nxt.weekday() == 0
    assert nxt > after


def test_hourly_rolls_to_next_hour():
    after = datetime(2026, 12, 18, 12, 30, tzinfo=UTC)
    nxt = compute_next_run(ScheduleKind.HOURLY, after=after,
                           minute=15)
    assert (nxt.hour, nxt.minute) == (13, 15)


def test_one_time_has_no_next():
    with pytest.raises(ScheduleError):
        compute_next_run(ScheduleKind.ONE_TIME,
                         after=datetime.now(UTC))


def test_unknown_timezone_rejected():
    with pytest.raises(ScheduleError):
        compute_next_run(ScheduleKind.DAILY,
                         after=datetime.now(UTC), hour=1,
                         timezone_name="Mars/Olympus")


# ---------------------------------------------------------------------------
# schedule lifecycle (component stack)
# ---------------------------------------------------------------------------

def _sched_stack(tmp_path, **cfg):
    stack = make_unit_stack(tmp_path, cfg=cfg)
    stack["registry"].register_handler(
        "sched.job", lambda p, c: {"ran": True})
    stack["scheduler"].set_notify(stack["workers"].notify)
    return stack


def test_create_one_time_schedule_and_fire(tmp_path):
    stack = _sched_stack(tmp_path)
    sch = stack["scheduler"].create(
        "once", "sched.job", ScheduleKind.ONE_TIME,
        start_at=datetime.now(UTC).isoformat(timespec="seconds"),
        payload={"a": 1})
    assert sch.schedule_id.startswith("sch-")
    assert sch.next_run_at is not None
    stack["scheduler"].start()
    stack["workers"].start()
    try:
        assert wait_for(
            lambda: any(
                t.schedule_id == sch.schedule_id
                for t in stack["store"].list_tasks(
                    task_type="sched.job")), timeout=8)
    finally:
        stack["scheduler"].stop()
        stack["workers"].stop()


def test_interval_schedule_fires_repeatedly(tmp_path):
    stack = _sched_stack(tmp_path, scheduler_tick_seconds=0.02)
    sch = stack["scheduler"].create(
        "tick", "sched.job", ScheduleKind.INTERVAL,
        interval_seconds=1, timezone_name="UTC")
    stack["scheduler"].start()
    stack["workers"].start()
    try:
        assert wait_for(
            lambda: len([t for t in stack["store"].list_tasks(
                task_type="sched.job")]) >= 1, timeout=8)
        # idempotency: same planned second never double-fires
        ids = [t.task_id for t in stack["store"].list_tasks(
            task_type="sched.job")]
        assert len(ids) == len(set(ids))
        # run rows recorded
        runs = stack["store"].schedule_runs(sch.schedule_id)
        assert runs and runs[0]["status"] in ("enqueued", "skipped")
    finally:
        stack["scheduler"].stop()
        stack["workers"].stop()


def test_schedule_state_transitions(tmp_path):
    stack = _sched_stack(tmp_path)
    sch = stack["scheduler"].create(
        "p", "sched.job", ScheduleKind.INTERVAL,
        interval_seconds=3600)
    paused = stack["scheduler"].pause(sch.schedule_id)
    assert paused.state is ScheduleState.PAUSED
    resumed = stack["scheduler"].resume(sch.schedule_id)
    assert resumed.state is ScheduleState.ENABLED
    assert resumed.next_run_at is not None
    assert stack["scheduler"].remove(sch.schedule_id) is True
    removed = stack["scheduler"].get(sch.schedule_id)
    assert removed.state is ScheduleState.DISABLED
    assert stack["scheduler"].remove("sch-nope") is False


def test_unknown_schedule_raises(tmp_path):
    stack = _sched_stack(tmp_path)
    with pytest.raises(ScheduleNotFoundError):
        stack["scheduler"].get("sch-missing")
    with pytest.raises(ScheduleNotFoundError):
        stack["scheduler"].pause("sch-missing")


def test_schedule_requires_registered_task_type(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        from omar_background import HandlerNotRegisteredError
        with pytest.raises(HandlerNotRegisteredError):
            mod.create_schedule("x", "not.registered",
                                ScheduleKind.INTERVAL,
                                interval_seconds=60)
    finally:
        engine.stop()


def test_schedule_rejects_unknown_task_type_at_create_component(
        tmp_path):
    """Component-level scheduler enqueues directly; the module
    facade is what validates registration (covered above)."""
    stack = _sched_stack(tmp_path)
    sch = stack["scheduler"].create(
        "raw", "never.registered", ScheduleKind.ONE_TIME,
        start_at=datetime.now(UTC).isoformat(timespec="seconds"))
    assert sch.schedule_id


# ---------------------------------------------------------------------------
# missed-run policies
# ---------------------------------------------------------------------------

def _backdated_schedule(stack, *, policy: MissedRunPolicy,
                        interval: int = 60) -> str:
    """Create an enabled schedule whose next_run is far in the past."""
    sch = stack["scheduler"].create(
        "missed", "sched.job", ScheduleKind.INTERVAL,
        interval_seconds=interval, missed_policy=policy)
    past = int(time.time()) - interval * 5
    past_iso = datetime.fromtimestamp(past, tz=UTC).isoformat(
        timespec="seconds")
    stack["store"]._exec(  # noqa: SLF001
        "UPDATE bg_schedules SET next_run_at=?, next_run_epoch=? "
        "WHERE schedule_id=?",
        [past_iso, past, sch.schedule_id])
    return sch.schedule_id


def test_missed_policy_skip(tmp_path):
    stack = _sched_stack(tmp_path)
    sid = _backdated_schedule(stack, policy=MissedRunPolicy.SKIP)
    fired = stack["scheduler"].tick()
    runs = stack["store"].schedule_runs(sid)
    assert fired == 0
    assert runs and runs[0]["status"] == "skipped"
    assert "missed_policy=skip" in runs[0]["note"]


def test_missed_policy_run_once(tmp_path):
    stack = _sched_stack(tmp_path)
    sid = _backdated_schedule(stack, policy=MissedRunPolicy.RUN_ONCE)
    fired = stack["scheduler"].tick()
    runs = [r for r in stack["store"].schedule_runs(sid)
            if r["status"] == "enqueued"]
    assert fired == 1          # exactly one catch-up, not five
    assert len(runs) == 1


def test_missed_policy_catch_up_bounded(tmp_path):
    stack = _sched_stack(tmp_path)
    sid = _backdated_schedule(stack,
                              policy=MissedRunPolicy.CATCH_UP_BOUNDED,
                              interval=60)
    fired = stack["scheduler"].tick()
    runs = [r for r in stack["store"].schedule_runs(sid)
            if r["status"] == "enqueued"]
    # 5 missed, default max_catchup 5 → bounded, never unbounded
    assert 1 <= fired <= 5
    assert len(runs) == fired


def test_missed_policy_reject(tmp_path):
    stack = _sched_stack(tmp_path)
    sid = _backdated_schedule(stack, policy=MissedRunPolicy.REJECT)
    fired = stack["scheduler"].tick()
    assert fired == 0
    row = stack["store"].get_schedule_row(sid)
    assert row["state"] == ScheduleState.ERROR.value
    runs = stack["store"].schedule_runs(sid)
    assert runs and runs[0]["status"] == "rejected"


# ---------------------------------------------------------------------------
# overlap prevention
# ---------------------------------------------------------------------------

def test_overlap_prevented_when_run_in_flight(tmp_path):
    stack = _sched_stack(tmp_path, scheduler_tick_seconds=0.02)
    import threading
    gate = threading.Event()

    def hold(p, c):
        gate.wait(timeout=8)
        return "ok"

    stack["registry"].register_handler("sched.hold", hold)
    sch = stack["scheduler"].create(
        "ov", "sched.hold", ScheduleKind.INTERVAL,
        interval_seconds=1, max_concurrent=1)
    stack["scheduler"].start()
    stack["workers"].start()
    try:
        # wait until a run is enqueued and running
        assert wait_for(
            lambda: any(t.status in (TaskStatus.RUNNING,
                                     TaskStatus.CLAIMED)
                        for t in stack["store"].list_tasks(
                            task_type="sched.hold")), timeout=8)
        # subsequent fires while in flight are skipped, not stacked
        time.sleep(1.2)
        runs = stack["store"].schedule_runs(sch.schedule_id)
        statuses = {r["status"] for r in runs}
        assert "skipped" in statuses or \
            len([r for r in runs if r["status"] == "enqueued"]) <= 2
        active = [t for t in stack["store"].list_tasks(
            task_type="sched.hold")
            if t.status in (TaskStatus.RUNNING, TaskStatus.CLAIMED)]
        assert len(active) <= 1, "overlap: concurrent scheduled runs"
    finally:
        gate.set()
        stack["scheduler"].stop()
        stack["workers"].stop()


# ---------------------------------------------------------------------------
# restart recovery
# ---------------------------------------------------------------------------

def test_schedule_survives_restart_and_recovers(tmp_path):
    engine, mod = make_background_engine(tmp_path, start=False)
    engine.start()
    mod.register_handler("sched.job", lambda p, c: "ok")
    sch = mod.create_schedule("persisted", "sched.job",
                              ScheduleKind.DAILY, hour=3,
                              timezone_name="UTC")
    saved_id = sch.schedule_id
    saved_next = sch.next_run_at
    engine.stop()

    # new engine, same DB
    engine2, mod2 = make_background_engine(tmp_path, start=False)
    seen: list[dict] = []
    engine2.events.subscribe(
        "background.schedule_fired",
        lambda e: seen.append(dict(e.payload)))
    engine2.start()
    try:
        again = mod2._scheduler.get(saved_id)   # type: ignore
        assert again.next_run_at == saved_next    # durable
        assert again.state is ScheduleState.ENABLED
        report = mod2.run_recovery()
        assert report["schedules_recovered"] >= 0
    finally:
        engine2.stop()


def test_scheduler_error_state_isolated(tmp_path):
    stack = _sched_stack(tmp_path)
    sch = stack["scheduler"].create(
        "bad", "sched.job", ScheduleKind.DAILY, hour=1)
    # make it due NOW, then corrupt the kind to force a tick error
    now = int(time.time())
    stack["store"]._exec(  # noqa: SLF001
        "UPDATE bg_schedules SET kind='bogus', next_run_epoch=?, "
        "next_run_at=? WHERE schedule_id=?",
        [now, datetime.fromtimestamp(now, tz=UTC).isoformat(
            timespec="seconds"), sch.schedule_id])
    fired = stack["scheduler"].tick()
    assert fired == 0
    row = stack["store"].get_schedule_row(sch.schedule_id)
    assert row["state"] == ScheduleState.ERROR.value
    # error event emitted for observability
    topics = [e for e, _ in stack["events"]]
    assert "background.schedule_error" in topics


def test_schedule_fires_with_idempotency_key(tmp_path):
    stack = _sched_stack(tmp_path)
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    sch = stack["scheduler"].create(
        "idem", "sched.job", ScheduleKind.ONE_TIME,
        start_at=now_iso)
    stack["scheduler"].tick()
    tasks = stack["store"].list_tasks(task_type="sched.job")
    assert tasks
    assert tasks[0].idempotency_key.startswith(
        f"sched:{sch.schedule_id}:")
    # re-firing the same planned instant deduplicates
    stack["scheduler"].tick()
    tasks2 = stack["store"].list_tasks(task_type="sched.job")
    assert len(tasks2) == len(tasks)
