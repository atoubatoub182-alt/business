"""Cache integration — ONE cache implementation, pluggable backends.

There is exactly one caching engine in this project:
:class:`omar_ai.cache.ResponseCache` (TTL, LRU, namespace isolation,
sensitive-namespace bypass, stats, EventBus emission). This module
does **not** reimplement it. It provides:

* :class:`DataCache` — the unified cache interface used by the data
  layer (generic key material, namespaces, TTL, invalidation,
  stampede-safe ``get_or_load``).
* :class:`AiCacheBackend` — adapts an existing ``ResponseCache``
  (typically the ``ai.cache`` service from Phase 1.2) as the backing
  store. When the AI module is present, data caching SHARES its cache
  instance — no duplicate cache.
* :class:`MemoryCacheBackend` — the same ``ResponseCache`` created
  locally (still not a second implementation) for engines that run
  without the AI module.
* :class:`RedisCacheBackend` — interface prepared, deliberately raises
  :class:`~omar_data.errors.BackendUnavailableError`: no Redis server
  exists here and none is assumed.

Sensitive-data policy: namespaces flagged sensitive (or matching the
backend's sensitive prefixes) are NEVER cached — enforced by the
underlying ResponseCache policy; this layer surfaces it as
``bypassed`` stats instead of silently storing.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from omar_ai.cache import CachePolicy, ResponseCache

from .errors import BackendUnavailableError, DataValidationError
from .types import validate_namespace

__all__ = [
    "CacheBackend",
    "AiCacheBackend",
    "MemoryCacheBackend",
    "RedisCacheBackend",
    "DataCache",
    "CacheEntryStats",
]


class CacheBackend(ABC):
    """Minimal backend contract (what DataCache needs)."""

    @abstractmethod
    def get(self, key: str, *, namespace: str) -> Any | None: ...

    @abstractmethod
    def put(
        self, key: str, value: Any, *, namespace: str,
        ttl_seconds: float | None = None,
    ) -> bool: ...

    @abstractmethod
    def invalidate(self, key: str, *, namespace: str) -> bool: ...

    @abstractmethod
    def clear(self) -> int: ...

    @abstractmethod
    def stats(self) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class CacheEntryStats:
    """Snapshot counters exposed by :meth:`DataCache.snapshot`."""

    backend: str
    size: int
    hits: int
    misses: int
    stores: int
    evictions: int
    expired: int
    rejected: int
    bypassed_sensitive: int
    stampede_waits: int
    hit_rate: float


class _ResponseCacheAdapter(CacheBackend):
    """Shared adapter over omar_ai's ResponseCache (the ONE engine)."""

    backend_name = "response-cache"

    def __init__(self, cache: ResponseCache) -> None:
        self._cache = cache
        self._bypassed = 0

    @property
    def inner(self) -> ResponseCache:
        return self._cache

    def get(self, key: str, *, namespace: str) -> Any | None:
        before = self._cache.stats["misses"]
        value = self._cache.get(key, namespace=namespace)
        # A sensitive namespace reads as a miss without incrementing
        # the miss counter — track the bypass explicitly.
        if value is None and self._cache.stats["misses"] == before:
            if not self._cache.policy.enabled:
                self._bypassed += 1
        return value

    def put(
        self, key: str, value: Any, *, namespace: str,
        ttl_seconds: float | None = None,
    ) -> bool:
        stored = self._cache.put(
            key, value, namespace=namespace, ttl_seconds=ttl_seconds
        )
        if not stored:
            self._bypassed += 1
        return stored

    def invalidate(self, key: str, *, namespace: str) -> bool:
        # namespace check: never touch another namespace's entry even
        # if the caller derived a colliding key.
        item = self._cache.get(key, namespace=namespace)
        if item is None:
            # get() may have counted a miss; that is acceptable here.
            return False
        return self._cache.invalidate(key)

    def clear(self) -> int:
        return self._cache.clear()

    def stats(self) -> Mapping[str, Any]:
        snap = dict(self._cache.snapshot())
        snap["backend"] = self.backend_name
        snap["bypassed_sensitive"] = self._bypassed
        return snap


class AiCacheBackend(_ResponseCacheAdapter):
    """Adapter over the AI module's shared ``ai.cache`` instance."""

    backend_name = "ai-shared"


class MemoryCacheBackend(_ResponseCacheAdapter):
    """Local ResponseCache instance (for engines without the AI module).

    Still the SAME implementation class as the AI cache — the memory
    'backend' of the unified interface, not a parallel cache.
    """

    backend_name = "memory"

    def __init__(self, policy: CachePolicy | None = None) -> None:
        super().__init__(ResponseCache(policy or CachePolicy()))


class RedisCacheBackend(CacheBackend):
    """Redis adapter — interface prepared, runtime NOT available.

    Construction raises :class:`BackendUnavailableError` on purpose:
    no Redis server, client library, or subscription exists in this
    environment. When one is legitimately added later, implement
    ``get/put/invalidate/clear/stats`` against it; DataCache needs no
    changes.
    """

    backend_name = "redis"

    def __init__(self, url: str = "redis://localhost:6379/0") -> None:
        raise BackendUnavailableError(
            "Redis backend is not available: no Redis server or client "
            "library is configured in this environment (interface "
            "prepared only — NOT implemented)",
            context={"url": url.split("@")[-1], "backend": "redis"},
        )

    # -- interface (unreachable; declared for clarity) --------------------
    def get(self, key: str, *, namespace: str) -> Any | None:  # pragma: no cover
        raise BackendUnavailableError("redis unavailable")

    def put(self, key, value, *, namespace, ttl_seconds=None):  # pragma: no cover
        raise BackendUnavailableError("redis unavailable")

    def invalidate(self, key: str, *, namespace: str) -> bool:  # pragma: no cover
        raise BackendUnavailableError("redis unavailable")

    def clear(self) -> int:  # pragma: no cover
        raise BackendUnavailableError("redis unavailable")

    def stats(self) -> Mapping[str, Any]:  # pragma: no cover
        raise BackendUnavailableError("redis unavailable")


class DataCache:
    """Unified data cache: namespaces, TTL, invalidation, single-flight.

    Key material is caller-provided plus an explicit namespace —
    entries from different namespaces can never collide (the
    underlying ResponseCache also double-checks namespace on read).

    Stampede protection: ``get_or_load`` uses a per-key single-flight
    lock so N concurrent misses trigger exactly ONE loader call; the
    waiters block, then read the stored value.
    """

    def __init__(
        self,
        backend: CacheBackend,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        default_ttl_seconds: float | None = None,
    ) -> None:
        self._backend = backend
        self._emit = emit
        self._default_ttl = default_ttl_seconds
        self._lock = threading.RLock()
        self._inflight: dict[str, threading.Event] = {}
        self._stampede_waits = 0
        self._local_hits = 0
        self._local_misses = 0

    @property
    def backend(self) -> CacheBackend:
        return self._backend

    # -- key derivation ---------------------------------------------------
    @staticmethod
    def storage_key(namespace: str, key: str) -> str:
        """Composite storage key: namespace is folded into the key.

        The shared ``ResponseCache`` stores entries by raw key, so two
        namespaces using the same logical key would otherwise clobber
        each other's entry. Folding the namespace in makes collision
        impossible *before* the value reaches the backend.
        """
        validate_namespace(namespace)
        if not isinstance(key, str) or not key:
            raise DataValidationError(
                "cache key must be a non-empty string",
                context={"namespace": namespace},
            )
        blob = f"{namespace}\x00{key}"
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    @staticmethod
    def make_key(
        *, namespace: str, key: str, version: str = "1",
        **material: Any,
    ) -> str:
        """Deterministic SHA-256 key over namespace+key+version+extra.

        ``version`` lets callers bust the cache on schema/format
        changes without touching stored entries.
        """
        validate_namespace(namespace)
        if not isinstance(key, str) or not key:
            raise DataValidationError(
                "cache key must be a non-empty string",
                context={"namespace": namespace},
            )
        blob = json.dumps(
            {
                "v": version,
                "ns": namespace,
                "k": key,
                "extra": {k: material[k] for k in sorted(material)},
            },
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    # -- operations -------------------------------------------------------
    def get(self, key: str, *, namespace: str) -> Any | None:
        skey = self.storage_key(namespace, key)
        value = self._backend.get(skey, namespace=namespace)
        if value is None:
            with self._lock:
                self._local_misses += 1
        else:
            with self._lock:
                self._local_hits += 1
        return value

    def put(
        self,
        key: str,
        value: Any,
        *,
        namespace: str,
        ttl_seconds: float | None = None,
    ) -> bool:
        skey = self.storage_key(namespace, key)
        ttl = (
            ttl_seconds if ttl_seconds is not None else self._default_ttl
        )
        ok = self._backend.put(
            skey, value, namespace=namespace, ttl_seconds=ttl
        )
        if ok and self._emit:
            self._emit(
                "data.cache.stored",
                {"namespace": namespace, "ttl_seconds": ttl},
            )
        return ok

    def invalidate(self, key: str, *, namespace: str) -> bool:
        skey = self.storage_key(namespace, key)
        return self._backend.invalidate(skey, namespace=namespace)

    def clear(self) -> int:
        n = self._backend.clear()
        if self._emit:
            self._emit("data.cache.cleared", {"entries": n})
        return n

    def get_or_load(
        self,
        key: str,
        loader: Callable[[], Any],
        *,
        namespace: str,
        ttl_seconds: float | None = None,
    ) -> Any:
        """Single-flight read-through: one loader call per key.

        If the loader raises, waiters retry the loader themselves (a
        failure is never cached).
        """
        validate_namespace(namespace)
        cached = self.get(key, namespace=namespace)
        if cached is not None:
            return cached

        flight_id = f"{namespace}:{key}"
        with self._lock:
            event = self._inflight.get(flight_id)
            if event is None:
                event = threading.Event()
                self._inflight[flight_id] = event
                leader = True
            else:
                leader = False
                self._stampede_waits += 1

        if not leader:
            event.wait(timeout=30.0)
            cached = self.get(key, namespace=namespace)
            if cached is not None:
                return cached
            # Leader failed (or stored a falsy value) — try ourselves.
            # Recursion is bounded: each retry either becomes the new
            # leader (and raises/returns) or finds the stored value.
            return self.get_or_load(
                key, loader, namespace=namespace,
                ttl_seconds=ttl_seconds,
            )

        try:
            value = loader()
            if value is not None:
                self.put(
                    key, value, namespace=namespace,
                    ttl_seconds=ttl_seconds,
                )
            return value
        finally:
            with self._lock:
                self._inflight.pop(flight_id, None)
            event.set()

    # -- observability ----------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        backend_stats = dict(self._backend.stats())
        with self._lock:
            waits = self._stampede_waits
            hits = self._local_hits
            misses = self._local_misses
        total = hits + misses
        return {
            "backend": backend_stats.get(
                "backend", getattr(self._backend, "backend_name", "?")
            ),
            "size": backend_stats.get("size", 0),
            "hits": backend_stats.get("hits", hits),
            "misses": backend_stats.get("misses", misses),
            "stores": backend_stats.get("stores", 0),
            "evictions": backend_stats.get("evictions", 0),
            "expired": backend_stats.get("expired", 0),
            "rejected": backend_stats.get("rejected", 0),
            "bypassed_sensitive": backend_stats.get(
                "bypassed_sensitive", 0
            ),
            "stampede_waits": waits,
            "hit_rate": round(
                backend_stats.get(
                    "hit_rate",
                    (hits / total) if total else 0.0,
                ),
                4,
            ),
            "policy": backend_stats.get("enabled", True),
        }
