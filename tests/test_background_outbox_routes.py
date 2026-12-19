"""Phase 1.7 — transactional outbox + event→task routes."""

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
    subscribe,
    wait_for,
)

from omar_background import (  # noqa: E402
    OutboxStatus,
    TaskStatus,
)


# ---------------------------------------------------------------------------
# durable publish → dispatch → ack
# ---------------------------------------------------------------------------

def test_publish_persists_before_dispatch(tmp_path):
    stack = make_unit_stack(tmp_path)
    oid = stack["outbox"].publish("demo.topic", {"x": 1})
    row = stack["store"].get_outbox(oid)
    assert row is not None
    assert row["status"] == OutboxStatus.PENDING.value
    assert row["attempts"] == 0
    # not yet delivered (no drain yet)
    assert row["delivered_at"] is None


def test_drain_delivers_and_acks(tmp_path):
    stack = make_unit_stack(tmp_path)

    class FakeBus:
        def __init__(self):
            self.published = []

        def publish(self, topic, payload):
            self.published.append((topic, dict(payload)))

    bus = FakeBus()
    stack["outbox"]._bus = bus   # noqa: SLF001 — test injection
    oid = stack["outbox"].publish("demo.ok", {"v": "hello"})
    n = stack["outbox"].drain_once()
    assert n == 1
    assert bus.published == [("demo.ok", {"v": "hello"})]
    row = stack["store"].get_outbox(oid)
    assert row["status"] == OutboxStatus.DELIVERED.value
    assert row["attempts"] == 1
    assert row["delivered_at"] is not None
    attempts = stack["store"].outbox_attempts(oid)
    assert attempts and attempts[0]["outcome"] == "delivered"


def test_failed_delivery_retries_then_dead_letters(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"outbox_max_attempts": 3})

    class FlakyBus:
        def __init__(self):
            self.calls = 0

        def publish(self, topic, payload):
            self.calls += 1
            raise RuntimeError("bus down")

    bus = FlakyBus()
    stack["outbox"]._bus = bus   # noqa: SLF001
    stack["outbox"]._backoff = 0.01  # noqa: SLF001 — instant retry
    oid = stack["outbox"].publish("demo.fail", {"n": 1})
    # attempt 1 → failed with backoff
    stack["outbox"].drain_once()
    row = stack["store"].get_outbox(oid)
    assert row["status"] == OutboxStatus.FAILED.value
    assert row["attempts"] == 1
    # force due now for subsequent attempts
    for _ in range(4):
        stack["store"].update_outbox(oid, {
            "next_attempt_epoch": int(time.time()) - 1})
        stack["outbox"].drain_once()
    row = stack["store"].get_outbox(oid)
    assert row["status"] == OutboxStatus.DEAD_LETTERED.value
    assert row["attempts"] >= 3
    assert bus.calls >= 3
    # dead letter recorded — never silent loss
    dlqs = stack["store"].list_dead_letters(object_type="outbox")
    assert any(d["object_id"] == oid for d in dlqs)
    # attempts ledger complete
    attempts = stack["store"].outbox_attempts(oid)
    assert any(a["outcome"] == "dead_lettered" for a in attempts)


def test_replay_requeues_dead_lettered(tmp_path):
    stack = make_unit_stack(tmp_path,
                            cfg={"outbox_max_attempts": 3})

    class FlakyBus:
        def __init__(self):
            self.fail = True
            self.published = []

        def publish(self, topic, payload):
            if self.fail:
                raise RuntimeError("down")
            self.published.append(topic)

    bus = FlakyBus()
    stack["outbox"]._bus = bus       # noqa: SLF001
    stack["outbox"]._backoff = 0.01  # noqa: SLF001
    oid = stack["outbox"].publish("demo.replay", {"k": 1})
    for _ in range(4):
        stack["store"].update_outbox(oid, {
            "next_attempt_epoch": int(time.time()) - 1})
        stack["outbox"].drain_once()
    assert stack["store"].get_outbox(oid)["status"] == \
        OutboxStatus.DEAD_LETTERED.value
    bus.fail = False
    res = stack["outbox"].replay(outbox_id=oid)
    assert res["replayed"] == 1
    stack["outbox"].drain_once()
    row = stack["store"].get_outbox(oid)
    assert row["status"] == OutboxStatus.DELIVERED.value
    assert bus.published == ["demo.replay"]


def test_duplicate_delivery_suppressed_in_window(tmp_path):
    stack = make_unit_stack(tmp_path)

    class CountingBus:
        def __init__(self):
            self.n = 0

        def publish(self, topic, payload):
            self.n += 1

    bus = CountingBus()
    stack["outbox"]._bus = bus   # noqa: SLF001
    oid = stack["outbox"].publish("demo.dup", {"t": 1})
    stack["outbox"].drain_once()
    assert bus.n == 1
    # force the row back to pending (simulated at-least-once redelivery)
    stack["store"].update_outbox(oid, {
        "status": OutboxStatus.PENDING.value,
        "next_attempt_epoch": int(time.time()) - 1})
    stack["outbox"].drain_once()
    # within the dedup window → suppressed, no double-publish
    assert bus.n == 1


def test_outbox_drains_on_module_shutdown(tmp_path):
    engine, mod = make_background_engine(
        tmp_path,
        with_events=["background.task_enqueued"])
    mod.register_handler("o.t", lambda p, c: "ok")
    # publish happens implicitly via submit → emit → outbox
    res = mod.submit("o.t", {})
    assert res.admitted
    # shutdown drains once before stopping the dispatcher
    engine.stop()
    seen_topics = []
    # event should exist on the bus (delivered during shutdown drain)
    # verify via a fresh engine reading outbox state
    engine2, mod2 = make_background_engine(tmp_path, start=False)
    engine2.start()
    try:
        rows = mod2._store.list_outbox(
            status=OutboxStatus.DELIVERED.value, limit=100)
        assert any("task_enqueued" in r["topic"] for r in rows), \
            "outbox not drained on shutdown"
    finally:
        engine2.stop()


# ---------------------------------------------------------------------------
# routes — external events → registered handlers only
# ---------------------------------------------------------------------------

def test_route_enqueues_on_matching_topic(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        mod.register_handler("route.echo", lambda p, c:
                             {"got": p.get("v")})
        mod.add_route("evidence.*", "route.echo", payload_path="data")
        # publish an external event on the bus
        engine.events.emit("evidence.recorded",
                           {"data": {"v": 42}, "id": "e1"})
        from background_utils import wait_for
        assert wait_for(
            lambda: any(t.task_type == "route.echo"
                        for t in mod.list_tasks(limit=50)),
            timeout=5)
        task = next(t for t in mod.list_tasks(limit=50)
                    if t.task_type == "route.echo")
        assert task.payload == {"v": 42}
    finally:
        engine.stop()


def test_route_rejects_unregistered_task_type(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        from omar_background import HandlerNotRegisteredError
        with pytest.raises(HandlerNotRegisteredError):
            mod.add_route("evidence.*", "not.registered")
    finally:
        engine.stop()


def test_own_events_never_rerouted(tmp_path):
    """Loop guard: background.* events must not trigger routes."""
    engine, mod = make_background_engine(tmp_path)
    try:
        mod.register_handler("route.loop", lambda p, c: "x")
        mod.add_route("background.*", "route.loop")
        mod.register_handler("loop.t", lambda p, c: "y")
        res = mod.submit("loop.t", {})
        assert res.admitted
        time.sleep(0.5)
        routed = [t for t in mod.list_tasks(limit=100)
                  if t.task_type == "route.loop"]
        assert routed == [], "background events re-routed (loop!)"
    finally:
        engine.stop()


def test_route_deduplicates_identical_events(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        mod.register_handler("route.once", lambda p, c: "x")
        mod.add_route("custom.ping", "route.once")
        payload = {"event_id": "same-1", "value": 7}
        engine.events.emit("custom.ping", payload)
        engine.events.emit("custom.ping", payload)
        time.sleep(0.6)
        routed = [t for t in mod.list_tasks(limit=100)
                  if t.task_type == "route.once"]
        # same event_id content → single task (effectively-once)
        assert len(routed) == 1
    finally:
        engine.stop()


def test_route_list_and_remove(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        mod.register_handler("route.a", lambda p, c: "x")
        r = mod.add_route("topic.a", "route.a")
        assert mod.list_routes()
        assert mod.remove_route(r["route_id"]) is True
        assert mod.remove_route(r["route_id"]) is False
        assert [x for x in mod.list_routes()
                if x["route_id"] == r["route_id"]] == []
    finally:
        engine.stop()


def test_route_guarantee_recorded(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        mod.register_handler("route.g", lambda p, c: "x")
        r = mod.add_route("g.*", "route.g",
                          guarantee="effectively_once")
        row = next(x for x in mod.list_routes()
                   if x["route_id"] == r["route_id"])
        assert row["guarantee"] == "effectively_once"
    finally:
        engine.stop()
