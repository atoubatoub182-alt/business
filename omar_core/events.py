"""Event coordination bus for the core architecture.

Topics are dotted strings (``module.active``, ``core.started``).
Handlers are invoked synchronously in subscription order; a failing
handler is *isolated* — it is logged, counted and never propagates to
the emitter.  This keeps event coordination from turning into an
uncontrolled error channel while still making failures observable via
``stats()`` and ``handler_errors``.
"""

from __future__ import annotations

import fnmatch
import threading
import time
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Callable, Mapping

from .errors import OmarError

Handler = Callable[["Event"], None]

_MAX_RECORDED_ERRORS = 50


class EventBusError(OmarError):
    code = "EVENT_BUS_ERROR"


@dataclass(frozen=True)
class Event:
    """An immutable event delivered to subscribers."""

    topic: str
    payload: Mapping[str, Any]
    source: str
    timestamp: float
    sequence: int

    def get(self, key: str, default: Any = None) -> Any:
        return self.payload.get(key, default)

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            f"Event(topic={self.topic!r}, source={self.source!r}, "
            f"sequence={self.sequence})"
        )


@dataclass
class _Subscription:
    topic: str
    handler: Handler
    order: int


class EventBus:
    """Synchronous, topic based event bus with wildcard patterns."""

    def __init__(self, *, handler_limit: int = 100) -> None:
        if handler_limit < 1:
            raise EventBusError(
                "handler_limit must be >= 1", context={"handler_limit": handler_limit}
            )
        self._handler_limit = handler_limit
        self._lock = threading.RLock()
        self._subs: dict[str, list[_Subscription]] = {}
        self._counter = 0
        self._seq = 0
        self._emitted = 0
        self._delivered = 0
        self._handler_error_count = 0
        self._handler_errors: list[tuple[str, str]] = []

    # -- subscription -----------------------------------------------------
    def subscribe(self, topic: str, handler: Handler) -> Callable[[], None]:
        """Subscribe ``handler`` to ``topic`` (may contain ``*`` wildcards).

        Returns an unsubscribe callable.
        """
        if not topic or not isinstance(topic, str):
            raise EventBusError(
                "topic must be a non-empty string", context={"topic": repr(topic)}
            )
        if not callable(handler):
            raise EventBusError(
                "handler must be callable", context={"topic": topic}
            )
        with self._lock:
            subs = self._subs.setdefault(topic, [])
            if len(subs) >= self._handler_limit:
                raise EventBusError(
                    f"Handler limit reached for topic {topic!r}",
                    context={"topic": topic, "limit": self._handler_limit},
                )
            self._counter += 1
            sub = _Subscription(topic=topic, handler=handler, order=self._counter)
            subs.append(sub)

        def _unsubscribe() -> None:
            with self._lock:
                bucket = self._subs.get(topic)
                if bucket and sub in bucket:
                    bucket.remove(sub)
                    if not bucket:
                        self._subs.pop(topic, None)

        return _unsubscribe

    def unsubscribe(self, topic: str, handler: Handler) -> bool:
        with self._lock:
            bucket = self._subs.get(topic)
            if not bucket:
                return False
            removed = False
            for sub in list(bucket):
                # ``==`` so bound methods compare equal (``is`` would fail:
                # each ``obj.method`` access builds a new bound method).
                if sub.handler is handler or sub.handler == handler:
                    bucket.remove(sub)
                    removed = True
            if not bucket:
                self._subs.pop(topic, None)
            return removed

    # -- emission ---------------------------------------------------------
    def emit(
        self,
        topic: str,
        payload: Mapping[str, Any] | None = None,
        *,
        source: str = "core",
    ) -> Event:
        """Emit an event to all matching subscribers (error isolated)."""
        if not topic or not isinstance(topic, str):
            raise EventBusError(
                "topic must be a non-empty string", context={"topic": repr(topic)}
            )
        with self._lock:
            self._seq += 1
            seq = self._seq
            matching: list[_Subscription] = []
            for pattern, subs in self._subs.items():
                if pattern == topic or fnmatch.fnmatchcase(topic, pattern):
                    matching.extend(subs)
            matching.sort(key=lambda s: s.order)
        event = Event(
            topic=topic,
            payload=MappingProxyType(dict(payload or {})),
            source=source,
            timestamp=time.time(),
            sequence=seq,
        )
        self._emitted += 1
        for sub in matching:
            try:
                sub.handler(event)
                self._delivered += 1
            except Exception as exc:  # noqa: BLE001 - isolation is the point
                with self._lock:
                    self._handler_error_count += 1
                    if len(self._handler_errors) < _MAX_RECORDED_ERRORS:
                        self._handler_errors.append(
                            (sub.topic, f"{type(exc).__name__}: {exc}")
                        )
        return event

    # -- introspection ----------------------------------------------------
    @property
    def handler_errors(self) -> tuple[tuple[str, str], ...]:
        with self._lock:
            return tuple(self._handler_errors)

    @property
    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "emitted": self._emitted,
                "delivered": self._delivered,
                "handler_errors": self._handler_error_count,
                "recorded_errors": len(self._handler_errors),
                "topics": len(self._subs),
                "subscriptions": sum(len(v) for v in self._subs.values()),
            }

    def topics(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._subs))

    def handler_count(self, topic: str) -> int:
        with self._lock:
            return len(self._subs.get(topic, ()))

    def clear(self) -> None:
        """Drop all subscriptions (used by tests and full shutdown)."""
        with self._lock:
            self._subs.clear()
