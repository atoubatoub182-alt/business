"""AI response cache: version-aware, namespace-isolated, policy-driven.

Key material — SHA-256 over:

* provider + model + adapter/protocol version
* prompt template id + version (when supplied)
* message contents + params + json schema
* **isolation namespace** (two users never share entries)
* cache schema version (bumping it invalidates everything)

Policies: TTL, max entries, max entry size, per-request opt-out
(``require_fresh``), sensitive-namespace bypass. Eviction: LRU.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Mapping

CACHE_SCHEMA_VERSION = "1"


@dataclass
class CachePolicy:
    enabled: bool = True
    default_ttl_seconds: float = 600.0
    max_entries: int = 512
    max_entry_bytes: int = 262_144      # 256 KiB
    #: Namespaces (prefix match) that must never be cached.
    sensitive_prefixes: tuple[str, ...] = ()

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> "CachePolicy":
        return cls(
            enabled=bool(cfg.get("enabled", True)),
            default_ttl_seconds=float(cfg.get("default_ttl_seconds", 600.0)),
            max_entries=int(cfg.get("max_entries", 512)),
            max_entry_bytes=int(cfg.get("max_entry_bytes", 262_144)),
            sensitive_prefixes=tuple(
                cfg.get("sensitive_prefixes", ()) or ()
            ),
        )


class ResponseCache:
    """Thread-safe LRU+TTL response cache."""

    def __init__(
        self,
        policy: CachePolicy | None = None,
        *,
        clock: Callable[[], float] = time.time,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self.policy = policy or CachePolicy()
        self._clock = clock
        self._emit = emit
        self._lock = threading.RLock()
        # key -> (stored_at, ttl_seconds, value, namespace)
        self._entries: "OrderedDict[str, tuple[float, float, Any, str]]" = (
            OrderedDict()
        )
        self.stats = {"hits": 0, "misses": 0, "stores": 0,
                      "evictions": 0, "expired": 0, "rejected": 0}

    # -- keys ------------------------------------------------------------
    @staticmethod
    def make_key(
        *,
        provider: str,
        model: str,
        provider_version: str,
        messages: list[Mapping[str, Any]],
        params: Mapping[str, Any],
        namespace: str,
        json_schema: Mapping[str, Any] | None = None,
        prompt_id: str | None = None,
        prompt_version: str | None = None,
    ) -> str:
        material = {
            "v": CACHE_SCHEMA_VERSION,
            "provider": provider,
            "model": model,
            "provider_version": provider_version,
            "messages": list(messages),
            "params": dict(params),
            "namespace": namespace,
            "schema": dict(json_schema) if json_schema else None,
            "prompt_id": prompt_id,
            "prompt_version": prompt_version,
        }
        blob = json.dumps(material, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def _sensitive(self, namespace: str) -> bool:
        if any(
            namespace.startswith(p) for p in self.policy.sensitive_prefixes
        ):
            return True
        # Defence in depth: namespaces marked sensitive by
        # ContextManager.make_namespace(..., sensitivity="sensitive")
        # are never cached, even without explicit policy entries.
        return namespace.endswith(":sensitive") or ":sensitive:" in namespace

    def _cacheable(self, namespace: str) -> bool:
        return (
            self.policy.enabled
            and not self._sensitive(namespace)
        )

    # -- operations ------------------------------------------------------
    def get(self, key: str, *, namespace: str) -> Any | None:
        if not self._cacheable(namespace):
            return None
        with self._lock:
            item = self._entries.get(key)
            if item is None:
                self.stats["misses"] += 1
                if self._emit:
                    self._emit("ai.cache.miss", {"namespace": namespace})
                return None
            stored_at, ttl, value, entry_ns = item
            if entry_ns != namespace:
                # Isolation belt-and-braces: even a (mis)derived key can
                # never read another namespace's entry.
                self.stats["misses"] += 1
                if self._emit:
                    self._emit("ai.cache.miss",
                               {"namespace": namespace,
                                "reason": "namespace_mismatch"})
                return None
            if self._clock() - stored_at > ttl:
                del self._entries[key]
                self.stats["expired"] += 1
                self.stats["misses"] += 1
                if self._emit:
                    self._emit("ai.cache.miss",
                               {"namespace": namespace, "reason": "expired"})
                return None
            self._entries.move_to_end(key)
            self.stats["hits"] += 1
            if self._emit:
                self._emit("ai.cache.hit", {"namespace": namespace})
            return value

    def put(
        self,
        key: str,
        value: Any,
        *,
        namespace: str,
        ttl_seconds: float | None = None,
    ) -> bool:
        """Store unless disabled/sensitive/oversized. Returns stored?"""
        if not self._cacheable(namespace):
            with self._lock:
                self.stats["rejected"] += 1
            return False
        blob = json.dumps(
            getattr(value, "as_dict", lambda: value)(),
            default=str,
        )
        if len(blob.encode("utf-8")) > self.policy.max_entry_bytes:
            with self._lock:
                self.stats["rejected"] += 1
            return False
        ttl = ttl_seconds if ttl_seconds is not None else (
            self.policy.default_ttl_seconds
        )
        with self._lock:
            self._entries[key] = (
                self._clock(), float(ttl), value, namespace
            )
            self._entries.move_to_end(key)
            self.stats["stores"] += 1
            while len(self._entries) > self.policy.max_entries:
                self._entries.popitem(last=False)
                self.stats["evictions"] += 1
        if self._emit:
            self._emit(
                "ai.cache.stored",
                {"namespace": namespace, "ttl_seconds": ttl},
            )
        return True

    def invalidate(self, key: str) -> bool:
        with self._lock:
            return self._entries.pop(key, None) is not None

    def clear(self) -> int:
        with self._lock:
            n = len(self._entries)
            self._entries.clear()
            return n

    def invalidate_where(self, predicate: Callable[[str], bool]) -> int:
        """Remove entries whose *key material* matches a predicate.

        Keys are opaque hashes, so callers build predicates over the
        same material used in :meth:`make_key` (e.g. re-deriving keys
        for a known message set).
        """
        with self._lock:
            doomed = [k for k in self._entries if predicate(k)]
            for k in doomed:
                del self._entries[k]
            return len(doomed)

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._entries)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self.policy.enabled,
                "size": len(self._entries),
                "max_entries": self.policy.max_entries,
                **self.stats,
                "hit_rate": (
                    round(
                        self.stats["hits"]
                        / max(1, self.stats["hits"] + self.stats["misses"]),
                        4,
                    )
                ),
            }


__all__ = ["CACHE_SCHEMA_VERSION", "CachePolicy", "ResponseCache"]
