"""Provider adapters: interface, registry, mock, GPT-6 Astra."""

from .base import (
    AIProvider,
    HealthStatus,
    ModelInfo,
    ProviderCapability,
    ProviderHealth,
    ProviderMetadata,
)
from .mock import MockProvider, SlowProvider, scripted_failure
from .registry import ProviderRegistry, build_default_registry

__all__ = [
    "AIProvider",
    "HealthStatus",
    "ModelInfo",
    "ProviderCapability",
    "ProviderHealth",
    "ProviderMetadata",
    "MockProvider",
    "SlowProvider",
    "scripted_failure",
    "ProviderRegistry",
    "build_default_registry",
]
