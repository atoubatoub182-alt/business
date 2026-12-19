"""ProviderRegistry — capability-based discovery + status reporting."""

from __future__ import annotations

import threading
from typing import Any, Callable, Iterable, Mapping

from ..errors import ProviderNotFoundError, RequestValidationError
from ..types import (
    AssetClass,
    DataCategory,
    ProviderAvailability,
    ProviderStatus,
    status_rank,
)
from .base import DataProvider, ProviderMetadata

StatusListener = Callable[[str, ProviderStatus, ProviderStatus, str], None]


class ProviderRegistry:
    """Register, discover and monitor providers.

    Discovery is capability-based: ``discover(category=…,
    asset_class=…)`` returns providers that declare support, ordered by
    health/verification rank (deterministic: rank, then id).
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._providers: dict[str, DataProvider] = {}
        self._listeners: list[StatusListener] = []

    # -- registration ------------------------------------------------------
    def register(self, provider: DataProvider) -> DataProvider:
        pid = provider.provider_id
        if not pid:
            raise RequestValidationError("provider_id must be non-empty")
        with self._lock:
            if pid in self._providers:
                raise RequestValidationError(
                    "duplicate provider id",
                    context={"provider_id": pid},
                )
            self._providers[pid] = provider
        return provider

    def register_many(self, providers: Iterable[DataProvider]) -> None:
        for p in providers:
            self.register(p)

    def unregister(self, provider_id: str) -> None:
        with self._lock:
            self._providers.pop(provider_id, None)

    def get(self, provider_id: str) -> DataProvider:
        with self._lock:
            p = self._providers.get(provider_id)
        if p is None:
            raise ProviderNotFoundError(
                "unknown provider",
                context={"provider_id": provider_id,
                         "known": self.ids()},
            )
        return p

    def ids(self) -> list[str]:
        with self._lock:
            return sorted(self._providers)

    def all(self) -> list[DataProvider]:
        with self._lock:
            return [self._providers[k] for k in sorted(self._providers)]

    def __len__(self) -> int:
        with self._lock:
            return len(self._providers)

    # -- discovery ---------------------------------------------------------
    def discover(
        self,
        *,
        category: DataCategory | None = None,
        asset_class: AssetClass | None = None,
        configured_only: bool = False,
        usable_only: bool = False,
    ) -> list[DataProvider]:
        out: list[DataProvider] = []
        for p in self.all():
            caps = p.metadata.capabilities
            if not caps.serves(category=category, asset_class=asset_class):
                continue
            avail = p.availability()
            if configured_only and not p.is_configured:
                continue
            if usable_only and not avail.usable:
                continue
            out.append(p)
        # deterministic: best status first, then provider id
        out.sort(
            key=lambda p: (
                status_rank(p.availability().status),
                p.health.consecutive_failures,
                p.provider_id,
            )
        )
        return out

    def select(
        self,
        *,
        category: DataCategory,
        asset_class: AssetClass | None = None,
        exclude: frozenset[str] = frozenset(),
    ) -> DataProvider | None:
        """Best usable provider for a request, or None."""
        for p in self.discover(
            category=category, asset_class=asset_class, usable_only=True
        ):
            if p.provider_id not in exclude and p.is_configured:
                return p
        return None

    # -- status reporting --------------------------------------------------
    def on_status_change(self, listener: StatusListener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def _notify(
        self, pid: str, old: ProviderStatus, new: ProviderStatus, reason: str
    ) -> None:
        for ln in list(self._listeners):
            try:
                ln(pid, old, new, reason)
            except Exception:  # noqa: BLE001 - listeners must not break registry
                pass

    def refresh_status(self, provider_id: str, *, reason: str = "") -> ProviderStatus:
        """Recompute a provider's status from availability + health."""
        p = self.get(provider_id)
        old = p.health.status
        avail = p.availability()
        # UNVERIFIED stays until a real success/failure moves it
        new = avail.status
        if old is ProviderStatus.UNVERIFIED and new in (
            ProviderStatus.CONFIGURED, ProviderStatus.IMPLEMENTED
        ):
            new = ProviderStatus.UNVERIFIED
        if old is not new:
            self._notify(provider_id, old, new, reason)
        return new

    def status_report(self) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        for p in self.all():
            avail = p.availability()
            rows.append(
                {
                    "provider_id": p.provider_id,
                    "name": p.metadata.name,
                    "status": avail.status.value,
                    "usable": avail.usable,
                    "reasons": list(avail.reasons),
                    "health": p.health.as_dict(),
                    "is_configured": p.is_configured,
                    "verification": p.metadata.verification.as_dict(),
                }
            )
        return {"providers": rows}

    def start_all(self) -> None:
        for p in self.all():
            p.start()

    def stop_all(self) -> None:
        for p in self.all():
            p.stop()


__all__ = ["ProviderRegistry"]
