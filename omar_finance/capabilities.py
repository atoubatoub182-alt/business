"""Provider capability declarations — finance-level view over the
existing ``omar_acquire`` provider registry.

A provider's declared abilities are surfaced EXACTLY as declared
(plus its verification/status); this layer never invents support.
"""

from __future__ import annotations

import threading
from typing import Any, Mapping

from .errors import CapabilityError
from .types import ProviderCapability


class CapabilityService:
    """Read-only capability discovery over ``acquisition.registry``."""

    def __init__(self, *, context: Any | None = None,
                 registry: Any | None = None) -> None:
        self._context = context
        self._explicit = registry
        self._lock = threading.RLock()

    def _registry(self) -> Any:
        if self._explicit is not None:
            return self._explicit
        if self._context is None:
            raise CapabilityError("no provider registry available",
                                  context={"service": "acquisition.registry"})
        reg = self._context.try_resolve("acquisition.registry")
        if reg is None:
            raise CapabilityError(
                "acquisition module not available",
                context={"service": "acquisition.registry"})
        return reg

    @staticmethod
    def _one(provider: Any) -> ProviderCapability:
        md = provider.metadata
        caps = md.capabilities
        status = "IMPLEMENTED"
        try:
            status = str(provider.status.value)  # type: ignore[attr-defined]
        except Exception:                     # noqa: BLE001
            pass
        verification = "UNVERIFIED"
        try:
            verification = str(md.verification.status)  # type: ignore[attr-defined]
        except Exception:                     # noqa: BLE001
            pass
        return ProviderCapability(
            provider_id=md.provider_id,
            name=md.name,
            asset_classes=tuple(sorted(
                a.value for a in caps.asset_classes)),
            data_categories=tuple(sorted(
                c.value for c in caps.data_categories)),
            intervals=tuple(sorted(caps.intervals)),
            historical=bool(caps.historical),
            realtime=bool(caps.realtime),
            update_frequency=str(caps.update_frequency.value),
            auth=str(md.auth.value),
            rate_limit={
                "requests": md.rate_limit.requests,
                "per_seconds": md.rate_limit.per_seconds,
                "daily_limit": md.rate_limit.daily_limit,
                "concurrency": md.rate_limit.concurrency,
                "documented": md.rate_limit.documented,
                "note": md.rate_limit.note,
            },
            limitations=tuple(md.limitations),
            verification=verification,
            status=status,
        )

    def list(self) -> list[ProviderCapability]:
        """All registered providers, deterministic order by id."""
        reg = self._registry()
        out = [self._one(p) for p in reg.all()]
        return sorted(out, key=lambda c: c.provider_id)

    def get(self, provider_id: str) -> ProviderCapability:
        reg = self._registry()
        try:
            provider = reg.get(str(provider_id))
        except Exception as exc:              # noqa: BLE001
            raise CapabilityError(
                f"unknown provider {provider_id!r}",
                context={"provider_id": str(provider_id)[:32]}) from exc
        return self._one(provider)

    def discover(self, *, category: str | None = None,
                 asset_class: str | None = None,
                 require_historical: bool = False
                 ) -> list[ProviderCapability]:
        """Providers declaring support for a data need, ranked by the
        acquire registry (health/verification), filtered honestly."""
        out = []
        for cap in self.list():
            if not cap.serves(category=category, asset_class=asset_class):
                continue
            if require_historical and not cap.historical:
                continue
            out.append(cap)
        return out

    def supports(self, *, category: str, asset_class: str | None = None
                 ) -> bool:
        """True when at least one provider DECLARES this capability."""
        return bool(self.discover(category=category,
                                  asset_class=asset_class))

    def status_report(self) -> Mapping[str, Any]:
        caps = self.list()
        return {
            "providers": len(caps),
            "by_status": _count(c.status for c in caps),
            "by_verification": _count(c.verification for c in caps),
            "categories": sorted({c for p in caps
                                  for c in p.data_categories}),
            "asset_classes": sorted({a for p in caps
                                     for a in p.asset_classes}),
            "live_verified": sorted(
                p.provider_id for p in caps
                if p.verification in {"VERIFIED", "VALIDATED"}
                and p.status in {"OPERATIONAL", "CONNECTED"}),
            "live_status": {
                p.provider_id: "UNVERIFIED" for p in caps},
            "live_status_note": (
                "this layer performs no live connectivity probes — "
                "declared capabilities are never upgraded to "
                "live-verified by assertion; offline sessions "
                "always report UNVERIFIED"),
        }


def _count(values: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items()))
