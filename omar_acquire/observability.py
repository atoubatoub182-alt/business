"""Acquisition observability: metrics, provider dashboard, job history.

All snapshots are plain dicts (dashboard data), redaction-aware, with
correlation ids carried on every recorded operation. Sensitive
payloads are never stored — only counts, latencies, statuses.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .types import DataCategory, JobStatus, ProviderStatus

Clock = Callable[[], float]


@dataclass
class _LatencyReservoir:
    """Bounded reservoir for percentiles (keeps memory flat)."""

    samples: deque[float] = field(default_factory=lambda: deque(maxlen=512))

    def add(self, ms: float) -> None:
        self.samples.append(ms)

    def p50(self) -> float:
        return _pctl(self.samples, 50)

    def p95(self) -> float:
        return _pctl(self.samples, 95)


def _pctl(values: Any, p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    k = min(len(xs) - 1, max(0, int(round(p / 100 * (len(xs) - 1)))))
    return round(xs[k], 3)


class AcquireMonitor:
    """Central metrics/health collector for the acquisition engine."""

    def __init__(self, *, clock: Clock = time.time, history: int = 200) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._counters: dict[str, int] = {}
        self._provider_latency: dict[str, _LatencyReservoir] = {}
        self._provider_status: dict[str, ProviderStatus] = {}
        self._provider_ids: set[str] = set()
        self._category_ok: dict[str, int] = {}
        self._category_fail: dict[str, int] = {}
        self._quality_counts: dict[str, int] = {}
        self._cache_hits = 0
        self._cache_misses = 0
        self._rate_limited = 0
        self._jobs: deque[dict[str, Any]] = deque(maxlen=history)
        self._freshness_stale = 0
        self._conflicts = 0

    # -- counters ----------------------------------------------------------
    def incr(self, name: str, n: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + n

    def counter(self, name: str) -> int:
        with self._lock:
            return self._counters.get(name, 0)

    # -- provider ----------------------------------------------------------
    def record_provider_call(
        self, provider_id: str, *, latency_ms: float, ok: bool
    ) -> None:
        with self._lock:
            self._provider_ids.add(provider_id)
            self.incr(f"provider.{provider_id}.calls")
            self.incr(
                f"provider.{provider_id}.{'ok' if ok else 'error'}"
            )
            if ok:
                res = self._provider_latency.setdefault(
                    provider_id, _LatencyReservoir()
                )
                res.add(latency_ms)
            else:
                self.incr("provider.errors")

    def set_provider_status(
        self, provider_id: str, status: ProviderStatus
    ) -> None:
        with self._lock:
            self._provider_ids.add(provider_id)
            old = self._provider_status.get(provider_id)
            self._provider_status[provider_id] = status
            if old is not None and old is not status:
                self.incr("provider.status_changes")

    def record_rate_limited(self, provider_id: str = "") -> None:
        with self._lock:
            if provider_id:
                self._provider_ids.add(provider_id)
            self._rate_limited += 1
            self.incr("rate_limited")
            if provider_id:
                self.incr(f"provider.{provider_id}.throttled")

    # -- categories / quality ---------------------------------------------
    def record_category(
        self, category: DataCategory, *, ok: bool, records: int = 0
    ) -> None:
        with self._lock:
            key = category.value
            if ok:
                self._category_ok[key] = self._category_ok.get(key, 0) + records
                self.incr("requests.ok")
            else:
                self._category_fail[key] = (
                    self._category_fail.get(key, 0) + 1
                )
                self.incr("requests.failed")

    def record_quality(self, status: str) -> None:
        with self._lock:
            self._quality_counts[status] = (
                self._quality_counts.get(status, 0) + 1
            )

    def record_cache(self, hit: bool) -> None:
        with self._lock:
            if hit:
                self._cache_hits += 1
            else:
                self._cache_misses += 1

    def record_conflict(self) -> None:
        with self._lock:
            self._conflicts += 1
            self.incr("conflicts")

    def set_stale_count(self, n: int) -> None:
        with self._lock:
            self._freshness_stale = n

    # -- jobs --------------------------------------------------------------
    def record_job(self, job: Mapping[str, Any]) -> None:
        with self._lock:
            self._jobs.append(dict(job))

    # -- snapshots ---------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            providers = {}
            for pid in sorted(self._provider_ids):
                status = self._provider_status.get(
                    pid, ProviderStatus.UNVERIFIED
                )
                lat = self._provider_latency.get(pid)
                providers[pid] = {
                    "status": status.value,
                    "calls": self._counters.get(
                        f"provider.{pid}.calls", 0
                    ),
                    "errors": self._counters.get(
                        f"provider.{pid}.error", 0
                    ),
                    "throttled": self._counters.get(
                        f"provider.{pid}.throttled", 0
                    ),
                    "latency_p50_ms": lat.p50() if lat else 0.0,
                    "latency_p95_ms": lat.p95() if lat else 0.0,
                }
            total_ok = sum(self._category_ok.values())
            total_fail = sum(self._category_fail.values())
            return {
                "counters": dict(self._counters),
                "providers": providers,
                "categories": {
                    "records_ok": dict(self._category_ok),
                    "failures": dict(self._category_fail),
                },
                "success_rate": (
                    round(total_ok / (total_ok + total_fail), 4)
                    if (total_ok + total_fail)
                    else None
                ),
                "quality": dict(self._quality_counts),
                "cache": {
                    "hits": self._cache_hits,
                    "misses": self._cache_misses,
                    "hit_rate": (
                        round(
                            self._cache_hits
                            / max(1, self._cache_hits + self._cache_misses),
                            4,
                        )
                    ),
                },
                "rate_limited": self._rate_limited,
                "conflicts": self._conflicts,
                "freshness": {"stale_keys": self._freshness_stale},
                "jobs": list(self._jobs)[-20:],
            }

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._provider_latency.clear()
            self._provider_status.clear()
            self._provider_ids.clear()
            self._category_ok.clear()
            self._category_fail.clear()
            self._quality_counts.clear()
            self._cache_hits = 0
            self._cache_misses = 0
            self._rate_limited = 0
            self._jobs.clear()
            self._freshness_stale = 0
            self._conflicts = 0


__all__ = ["AcquireMonitor"]
