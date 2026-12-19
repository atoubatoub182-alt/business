"""Memory observability — bounded counters, honest capability flags.

Separates: implemented / available / configured / operational /
live_verified. Semantic retrieval never reports healthy without a
real provider.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any, Mapping

from .models import utcnow_iso

_MAX_HISTORY = 500


class MemoryMonitor:
    """Thread-safe bounded counters + latency history."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}
        self._timings: deque[tuple[str, float]] = deque(
            maxlen=_MAX_HISTORY)
        self._event_failures: dict[str, int] = {}
        self._integrity_errors: list[dict[str, Any]] = []
        self._capabilities: dict[str, dict[str, Any]] = {}

    # -- counters --------------------------------------------------------
    def incr(self, key: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + amount

    def get(self, key: str) -> int:
        with self._lock:
            return self._counters.get(key, 0)

    def counters(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counters)

    # -- timing ----------------------------------------------------------
    def observe(self, operation: str, ms: float) -> None:
        with self._lock:
            self._timings.append((operation, float(ms)))

    def timing_stats(self, operation: str | None = None
                     ) -> dict[str, Any]:
        with self._lock:
            rows = [(op, ms) for op, ms in self._timings
                    if operation is None or op == operation]
        if not rows:
            return {"count": 0}
        values = [ms for _, ms in rows]
        values_sorted = sorted(values)
        return {
            "count": len(values),
            "operation": operation or "all",
            "avg_ms": round(sum(values) / len(values), 3),
            "min_ms": round(min(values), 3),
            "max_ms": round(max(values), 3),
            "p95_ms": round(values_sorted[
                min(len(values_sorted) - 1,
                    int(len(values_sorted) * 0.95))], 3),
        }

    # -- failures / integrity -------------------------------------------
    def record_event_failure(self, topic: str) -> None:
        with self._lock:
            self._event_failures[topic] = \
                self._event_failures.get(topic, 0) + 1

    def record_integrity_error(self, detail: Mapping[str, Any]) -> None:
        with self._lock:
            self._integrity_errors.append({
                "at": utcnow_iso(),
                "detail": {k: str(v)[:200]
                           for k, v in dict(detail).items()}})
            del self._integrity_errors[:-100]

    # -- capabilities ----------------------------------------------------
    def set_capability(self, name: str, **flags: Any) -> None:
        """Record honest capability state."""
        with self._lock:
            entry = self._capabilities.setdefault(name, {})
            entry.update(flags)

    def capabilities(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._capabilities.items()}

    # -- snapshot --------------------------------------------------------
    def snapshot(self, *, counts: Mapping[str, int] | None = None,
                 semantic_status: Mapping[str, Any] | None = None,
                 storage_bytes: int | None = None,
                 extra: Mapping[str, Any] | None = None
                 ) -> dict[str, Any]:
        """JSON-safe snapshot — counts/status only, no payload bodies."""
        out: dict[str, Any] = {
            "counters": self.counters(),
            "timings": {
                op: self.timing_stats(op)
                for op in sorted({op for op, _ in
                                  list(self._timings)})},
            "event_failures": dict(self._event_failures),
            "integrity_errors": len(self._integrity_errors),
            "capabilities": self.capabilities(),
            "snapshot_at": utcnow_iso(),
        }
        if counts is not None:
            out["table_counts"] = dict(counts)
        if semantic_status is not None:
            out["semantic_search"] = dict(semantic_status)
        if storage_bytes is not None:
            out["storage_bytes_approx"] = int(storage_bytes)
        if extra:
            out.update(dict(extra))
        return out
