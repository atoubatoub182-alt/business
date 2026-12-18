"""Provider Registry + Factory + capability discovery + health roll-up."""

from __future__ import annotations

import threading
from typing import Any, Callable, Mapping

from ..errors import (
    DuplicateProviderError,
    ProviderNotFoundError,
    ProviderUnavailableError,
)
from .base import (
    AIProvider,
    HealthStatus,
    ProviderCapability,
    ProviderHealth,
    ProviderMetadata,
)

ProviderFactory = Callable[[Mapping[str, Any]], AIProvider]


class ProviderRegistry:
    """Thread-safe registry of provider instances and factories.

    * **Registration** — instances directly, or *factories* by kind
      (``register_factory("astra", build)``) so configuration can
      instantiate providers lazily.
    * **Capability discovery** — query which providers/models satisfy a
      capability without touching them.
    * **Health** — aggregate per-provider health + availability.
    * **Lifecycle** — ``close()`` releases every provider connection
      (called by the AI module on shutdown).
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._providers: dict[str, AIProvider] = {}
        self._factories: dict[str, ProviderFactory] = {}

    # -- factories -------------------------------------------------------
    def register_factory(self, kind: str, factory: ProviderFactory) -> None:
        if not kind or not callable(factory):
            raise ValueError("factory registration requires kind + callable")
        with self._lock:
            self._factories[kind] = factory

    def create(self, kind: str, config: Mapping[str, Any]) -> AIProvider:
        with self._lock:
            factory = self._factories.get(kind)
        if factory is None:
            raise ProviderNotFoundError(
                f"No provider factory registered for kind {kind!r}",
                context={
                    "kind": kind,
                    "known_kinds": sorted(self._factories),
                },
            )
        provider = factory(dict(config))
        self.register(provider)
        return provider

    def has_factory(self, kind: str) -> bool:
        with self._lock:
            return kind in self._factories

    # -- registration ----------------------------------------------------
    def register(self, provider: AIProvider) -> None:
        pid = provider.metadata.id
        if not pid:
            raise ValueError("provider metadata.id must be non-empty")
        with self._lock:
            if pid in self._providers:
                raise DuplicateProviderError(
                    f"Provider {pid!r} already registered",
                    context={
                        "provider": pid,
                        "existing": pid,
                    },
                )
            self._providers[pid] = provider

    def replace(self, provider: AIProvider) -> None:
        """Explicit replacement (closes the previous instance)."""
        pid = provider.metadata.id
        with self._lock:
            old = self._providers.get(pid)
            self._providers[pid] = provider
        if old is not None and old is not provider:
            old.close()

    def remove(self, provider_id: str) -> None:
        with self._lock:
            provider = self._providers.pop(provider_id, None)
        if provider is None:
            raise ProviderNotFoundError(
                f"Provider {provider_id!r} not registered",
                context={"provider": provider_id,
                         "registered": self.ids()},
            )
        provider.close()

    # -- lookup ----------------------------------------------------------
    def get(self, provider_id: str) -> AIProvider:
        with self._lock:
            provider = self._providers.get(provider_id)
        if provider is None:
            raise ProviderNotFoundError(
                f"Provider {provider_id!r} not registered",
                context={"provider": provider_id,
                         "registered": self.ids()},
            )
        return provider

    def ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._providers))

    def all(self) -> tuple[AIProvider, ...]:
        with self._lock:
            return tuple(self._providers[k] for k in sorted(self._providers))

    def __len__(self) -> int:
        with self._lock:
            return len(self._providers)

    def __contains__(self, provider_id: object) -> bool:
        with self._lock:
            return provider_id in self._providers

    # -- capability discovery -------------------------------------------
    def capability_matrix(
        self,
    ) -> dict[str, dict[str, list[str]]]:
        """{provider_id: {model_id: [capabilities]}} — no I/O."""
        out: dict[str, dict[str, list[str]]] = {}
        for p in self.all():
            meta = p.metadata
            out[meta.id] = {
                m.id: [c.value for c in m.capabilities] for m in meta.models
            }
        return out

    def models_with_capability(
        self, cap: ProviderCapability
    ) -> list[tuple[str, str]]:
        """All (provider_id, model_id) pairs supporting ``cap``."""
        pairs: list[tuple[str, str]] = []
        for p in self.all():
            ok, _ = p.available()
            if not ok:
                continue
            for m in p.metadata.models:
                if m.supports(cap):
                    pairs.append((p.metadata.id, m.id))
        return sorted(pairs)

    def find_model(self, model_id: str) -> tuple[AIProvider, Any] | None:
        """Locate a provider hosting ``model_id`` (exact match)."""
        for p in self.all():
            info = p.metadata.model(model_id)
            if info is not None:
                return p, info
        return None

    # -- health ----------------------------------------------------------
    def health(self) -> dict[str, ProviderHealth]:
        """Availability + last-known health for every provider (no I/O)."""
        out: dict[str, ProviderHealth] = {}
        for p in self.all():
            ok, reason = p.available()
            health = p.check_health() if not ok else ProviderHealth(
                status=HealthStatus.UNKNOWN, reason="not probed yet"
            )
            if not ok:
                health = ProviderHealth(
                    status=HealthStatus.FAILED,
                    reason=reason,
                    checked_at=ProviderHealth().checked_at,
                )
            out[p.metadata.id] = health
        return out

    def available_providers(self) -> list[str]:
        return [
            p.metadata.id for p in self.all() if p.available()[0]
        ]

    def metadata_snapshot(self) -> list[dict[str, Any]]:
        return [p.metadata.as_dict() for p in self.all()]

    # -- lifecycle -------------------------------------------------------
    def close(self) -> None:
        with self._lock:
            providers = list(self._providers.values())
            self._providers.clear()
        for p in providers:
            try:
                p.close()
            except Exception:  # noqa: BLE001 - shutdown must not raise
                pass


def _translate_common(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Map generic config keys (``id``) onto provider constructors."""
    out = dict(cfg)
    pid = out.pop("id", None)
    if pid is not None:
        out.setdefault("provider_id", pid)
    return out


def _mock_factory(cfg: Mapping[str, Any]) -> AIProvider:
    from ..errors import AIConfigurationError
    from .mock import DEFAULT_MODELS, MockProvider

    out = _translate_common(cfg)
    models = out.pop("models", None)
    if models is not None:
        wanted = [str(m) for m in models]
        known = {m.id for m in DEFAULT_MODELS}
        unknown = [m for m in wanted if m not in known]
        if unknown:
            raise AIConfigurationError(
                f"unknown mock model(s): {unknown}",
                context={"known": sorted(known), "unknown": unknown},
            )
        out["models"] = tuple(
            m for m in DEFAULT_MODELS if m.id in set(wanted)
        )
    try:
        return MockProvider(**out)
    except TypeError as exc:
        raise AIConfigurationError(
            f"invalid mock provider config: {exc}",
            context={"config_keys": sorted(out)},
        ) from exc


def _astra_factory(cfg: Mapping[str, Any]) -> AIProvider:
    from ..errors import AIConfigurationError
    from .astra import AstraProvider

    out = _translate_common(cfg)
    try:
        return AstraProvider(**out)
    except TypeError as exc:
        raise AIConfigurationError(
            f"invalid astra provider config: {exc}",
            context={"config_keys": sorted(out)},
        ) from exc


def build_default_registry() -> ProviderRegistry:
    """Registry with built-in factories wired (mock + astra).

    Factories are wired for every built-in kind; *instantiation* is
    configuration-driven (nothing is created until configured).
    """
    registry = ProviderRegistry()
    registry.register_factory("mock", _mock_factory)
    registry.register_factory("astra", _astra_factory)
    return registry


__all__ = [
    "ProviderFactory",
    "ProviderRegistry",
    "build_default_registry",
    "ProviderUnavailableError",
]
