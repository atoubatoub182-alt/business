"""Data observability: operation logs, metrics, correlation, redaction.

Mirrors the AI monitor's shape (counters + latency percentiles +
bounded recent-log ring + correlation IDs) but for data operations.
Every logged payload passes through Phase 1.2 redaction — secrets
never reach a log line or event.
"""

from __future__ import annotations

import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from omar_ai.redaction import redact

__all__ = ["new_correlation_id", "DataOperation", "DataMonitor"]


def new_correlation_id() -> str:
    return uuid.uuid4().hex[:16]


@dataclass
class DataOperation:
    """One observed data operation."""

    op: str
    component: str
    correlation_id: str
    duration_ms: float
    ok: bool
    namespace: str = ""
    detail: Mapping[str, Any] = field(default_factory=dict)
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "component": self.component,
            "correlation_id": self.correlation_id,
            "duration_ms": round(self.duration_ms, 4),
            "ok": self.ok,
            "namespace": self.namespace,
            "detail": dict(self.detail),
            "error": self.error,
        }


class DataMonitor:
    """Metrics + bounded operation log for the data layer."""

    _OPS = (
        "db.query", "db.transaction", "repo.insert", "repo.update",
        "repo.delete", "repo.read", "migration.apply", "storage.put",
        "storage.get", "storage.delete", "cache.get", "cache.put",
        "vector.upsert", "vector.search", "backup.create",
        "backup.restore", "integrity.validate", "version.record",
    )

    def __init__(
        self,
        *,
        max_logs: int = 1000,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        latency_samples: int = 512,
    ) -> None:
        self._lock = threading.RLock()
        self._counters: dict[str, int] = {op: 0 for op in self._OPS}
        self._errors: dict[str, int] = {op: 0 for op in self._OPS}
        self._latencies: dict[str, deque[float]] = {
            op: deque(maxlen=latency_samples) for op in self._OPS
        }
        self._logs: deque[DataOperation] = deque(maxlen=max_logs)
        self._emit = emit
        self._started_ops = 0

    # -- recording --------------------------------------------------------
    def record(
        self,
        op: str,
        *,
        duration_ms: float,
        ok: bool = True,
        component: str = "",
        namespace: str = "",
        correlation_id: str = "",
        detail: Mapping[str, Any] | None = None,
        error: str = "",
    ) -> DataOperation:
        entry = DataOperation(
            op=op,
            component=component,
            correlation_id=correlation_id or new_correlation_id(),
            duration_ms=float(duration_ms),
            ok=bool(ok),
            namespace=namespace,
            detail=dict(detail or {}),
            error=str(error)[:300],
        )
        with self._lock:
            if op not in self._counters:
                self._counters[op] = 0
                self._errors[op] = 0
                self._latencies[op] = deque(maxlen=512)
            self._counters[op] += 1
            if not ok:
                self._errors[op] += 1
            self._latencies[op].append(entry.duration_ms)
            self._logs.append(entry)
        if self._emit:
            payload = entry.as_dict()
            payload.pop("detail", None)  # detail may carry large data
            self._emit("data.op", redact(payload))
        return entry

    class _Timer:
        def __init__(self, monitor: "DataMonitor", op: str, **kw: Any) -> None:
            self._m = monitor
            self._op = op
            self._kw = kw
            self._start = 0.0

        def __enter__(self) -> "DataMonitor._Timer":
            import time as _time

            self._start = _time.perf_counter()
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:
            import time as _time

            elapsed = (_time.perf_counter() - self._start) * 1000.0
            self._m.record(
                self._op,
                duration_ms=elapsed,
                ok=exc_type is None,
                error=(
                    f"{exc_type.__name__}: {exc}" if exc else ""
                ),
                **self._kw,
            )
            return False

    def time(self, op: str, **kw: Any) -> DataMonitor._Timer:
        """Context manager: records duration + success/failure."""
        return DataMonitor._Timer(self, op, **kw)

    # -- reading ----------------------------------------------------------
    @staticmethod
    def _pct(samples: list[float], p: float) -> float:
        if not samples:
            return 0.0
        ordered = sorted(samples)
        idx = min(len(ordered) - 1, max(0, round(p * (len(ordered) - 1))))
        return round(ordered[idx], 4)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            per_op: dict[str, Any] = {}
            for op, count in self._counters.items():
                samples = list(self._latencies.get(op, ()))
                if count == 0 and not samples:
                    continue
                per_op[op] = {
                    "count": count,
                    "errors": self._errors.get(op, 0),
                    "p50_ms": self._pct(samples, 0.50),
                    "p95_ms": self._pct(samples, 0.95),
                    "max_ms": round(max(samples), 4) if samples else 0.0,
                }
            total = sum(self._counters.values())
            total_errors = sum(self._errors.values())
            return {
                "operations_total": total,
                "errors_total": total_errors,
                "error_rate": round(
                    total_errors / total, 4
                ) if total else 0.0,
                "per_operation": per_op,
                "logs_buffered": len(self._logs),
            }

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._logs)[-limit:]
        return [redact(e.as_dict()) for e in reversed(items)]

    def errors(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            items = [e for e in self._logs if not e.ok][-limit:]
        return [redact(e.as_dict()) for e in reversed(items)]

    def reset(self) -> None:
        with self._lock:
            for op in list(self._counters):
                self._counters[op] = 0
                self._errors[op] = 0
                self._latencies[op].clear()
            self._logs.clear()
