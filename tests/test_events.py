"""Event bus tests: delivery, isolation, limits, patterns."""

import pytest

from omar_core import Event, EventBus
from omar_core.errors import OmarError


class TestSubscription:
    def test_emit_delivers_to_subscriber(self):
        bus = EventBus()
        received = []
        bus.subscribe("core.started", received.append)
        ev = bus.emit("core.started", {"n": 1})
        assert len(received) == 1
        assert received[0].topic == "core.started"
        assert received[0].get("n") == 1
        assert isinstance(ev, Event)

    def test_unsubscribe_callable(self):
        bus = EventBus()
        received = []
        unsub = bus.subscribe("t", received.append)
        bus.emit("t")
        unsub()
        bus.emit("t")
        assert len(received) == 1

    def test_unsubscribe_method(self):
        bus = EventBus()
        received = []
        bus.subscribe("t", received.append)
        assert bus.unsubscribe("t", received.append) is True
        bus.emit("t")
        assert received == []
        assert bus.unsubscribe("t", received.append) is False

    def test_multiple_handlers_in_subscription_order(self):
        bus = EventBus()
        order = []
        bus.subscribe("t", lambda e: order.append("first"))
        bus.subscribe("t", lambda e: order.append("second"))
        bus.emit("t")
        assert order == ["first", "second"]

    def test_wildcard_patterns(self):
        bus = EventBus()
        hits = []
        bus.subscribe("module.*", hits.append)
        bus.emit("module.active", {"m": "a"})
        bus.emit("core.started")
        bus.emit("module.failed", {"m": "b"})
        assert [e.topic for e in hits] == ["module.active", "module.failed"]

    def test_payload_is_immutable(self):
        bus = EventBus()
        captured = []
        bus.subscribe("t", captured.append)
        bus.emit("t", {"a": 1})
        with pytest.raises(TypeError):
            captured[0].payload["a"] = 2

    def test_missing_payload_defaults_empty(self):
        bus = EventBus()
        captured = []
        bus.subscribe("t", captured.append)
        bus.emit("t")
        assert dict(captured[0].payload) == {}

    def test_source_recorded(self):
        bus = EventBus()
        captured = []
        bus.subscribe("t", captured.append)
        bus.emit("t", source="mod.x")
        assert captured[0].source == "mod.x"

    def test_sequence_is_monotonic(self):
        bus = EventBus()
        captured = []
        bus.subscribe("t", captured.append)
        bus.emit("t")
        bus.emit("t")
        assert captured[0].sequence < captured[1].sequence


class TestIsolation:
    def test_handler_exception_does_not_propagate(self):
        bus = EventBus()
        hits = []

        def bad(_event):
            raise ValueError("handler exploded")

        bus.subscribe("t", bad)
        bus.subscribe("t", hits.append)  # must still run
        event = bus.emit("t")  # must not raise
        assert event.topic == "t"
        assert len(hits) == 1
        assert bus.stats["handler_errors"] == 1
        topic, message = bus.handler_errors[0]
        assert topic == "t"
        assert "handler exploded" in message

    def test_later_handlers_run_after_a_failure(self):
        bus = EventBus()
        order = []

        def bad(_e):
            raise RuntimeError("x")

        bus.subscribe("t", bad)
        bus.subscribe("t", lambda e: order.append("after"))
        bus.emit("t")
        assert order == ["after"]

    def test_recorded_errors_capped(self):
        bus = EventBus()
        bus.subscribe("t", lambda e: (_ for _ in ()).throw(RuntimeError("e")))
        for _ in range(100):
            bus.emit("t")
        assert len(bus.handler_errors) <= 50
        assert bus.stats["handler_errors"] == 100


class TestValidation:
    def test_empty_topic_rejected(self):
        bus = EventBus()
        with pytest.raises(OmarError):
            bus.subscribe("", lambda e: None)
        with pytest.raises(OmarError):
            bus.emit("")

    def test_non_callable_handler_rejected(self):
        bus = EventBus()
        with pytest.raises(OmarError):
            bus.subscribe("t", "not-callable")  # type: ignore[arg-type]

    def test_handler_limit_enforced(self):
        bus = EventBus(handler_limit=2)
        bus.subscribe("t", lambda e: None)
        bus.subscribe("t", lambda e: None)
        with pytest.raises(OmarError) as exc:
            bus.subscribe("t", lambda e: None)
        assert exc.value.context.get("limit") == 2

    def test_invalid_handler_limit(self):
        with pytest.raises(OmarError):
            EventBus(handler_limit=0)


class TestIntrospection:
    def test_stats_and_topics(self):
        bus = EventBus()
        bus.subscribe("a", lambda e: None)
        bus.subscribe("b", lambda e: None)
        bus.subscribe("a", lambda e: None)
        assert bus.topics() == ("a", "b")
        assert bus.handler_count("a") == 2
        assert bus.stats["subscriptions"] == 3
        assert bus.stats["emitted"] == 0
        bus.emit("a")
        assert bus.stats["emitted"] == 1
        assert bus.stats["delivered"] == 2  # two handlers on topic "a"

    def test_clear_removes_all(self):
        bus = EventBus()
        bus.subscribe("a", lambda e: None)
        bus.clear()
        assert bus.topics() == ()
        assert bus.handler_count("a") == 0
