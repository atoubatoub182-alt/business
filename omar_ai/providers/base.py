"""Abstract AI provider contract: capabilities, metadata, health, calls."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterator, Mapping

from ..types import ChatRequest, ProviderResponse, StreamChunk


class ProviderCapability(str, Enum):
    CHAT = "chat"
    STREAMING = "streaming"
    JSON_OBJECT = "json_object"
    JSON_SCHEMA = "json_schema"
    TOOLS = "tools"
    VISION = "vision"
    BATCH = "batch"
    REASONING_EFFORT = "reasoning_effort"


class HealthStatus(str, Enum):
    OK = "OK"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ModelInfo:
    """What one concrete model offers (all facts from verified config)."""

    id: str
    display_name: str = ""
    context_window: int | None = None
    max_output_tokens: int | None = None
    capabilities: tuple[ProviderCapability, ...] = (ProviderCapability.CHAT,)
    reasoning_efforts: tuple[str, ...] = ()
    # Pricing USD / 1M tokens; None = unknown (never invented).
    input_per_mtok: float | None = None
    output_per_mtok: float | None = None
    cached_input_per_mtok: float | None = None
    notes: str = ""

    def supports(self, cap: ProviderCapability) -> bool:
        return cap in self.capabilities


@dataclass(frozen=True)
class ProviderMetadata:
    """Identity + compatibility + verification provenance of a provider."""

    id: str
    name: str
    adapter_version: str            # our adapter's version
    protocol: str                   # e.g. "openai-responses-v1"
    models: tuple[ModelInfo, ...] = ()
    capabilities: tuple[ProviderCapability, ...] = ()
    # Verification state of the *documentation* backing this adapter:
    #   "verified-docs"  — facts confirmed against provider documentation
    #   "unverified"     — configured but not yet confirmed
    verification: str = "unverified"
    verification_sources: tuple[str, ...] = ()
    verification_date: str = ""
    notes: str = ""

    @property
    def model_ids(self) -> tuple[str, ...]:
        return tuple(m.id for m in self.models)

    def model(self, model_id: str) -> ModelInfo | None:
        for m in self.models:
            if m.id == model_id:
                return m
        return None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "adapter_version": self.adapter_version,
            "protocol": self.protocol,
            "models": [
                {
                    "id": m.id,
                    "display_name": m.display_name,
                    "context_window": m.context_window,
                    "max_output_tokens": m.max_output_tokens,
                    "capabilities": [c.value for c in m.capabilities],
                    "reasoning_efforts": list(m.reasoning_efforts),
                    "input_per_mtok": m.input_per_mtok,
                    "output_per_mtok": m.output_per_mtok,
                    "cached_input_per_mtok": m.cached_input_per_mtok,
                    "notes": m.notes,
                }
                for m in self.models
            ],
            "capabilities": [c.value for c in self.capabilities],
            "verification": self.verification,
            "verification_sources": list(self.verification_sources),
            "verification_date": self.verification_date,
            "notes": self.notes,
        }


@dataclass
class ProviderHealth:
    status: HealthStatus = HealthStatus.UNKNOWN
    reason: str = ""
    checked_at: float = 0.0
    consecutive_failures: int = 0
    last_latency_ms: float | None = None
    circuit_open: bool = False
    details: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "reason": self.reason,
            "checked_at": self.checked_at,
            "consecutive_failures": self.consecutive_failures,
            "last_latency_ms": self.last_latency_ms,
            "circuit_open": self.circuit_open,
            "details": dict(self.details),
        }


class AIProvider(ABC):
    """Everything a model provider must implement.

    Adding a new provider = subclassing this interface and registering
    it with the :class:`ProviderRegistry`. No core changes required.
    """

    @property
    @abstractmethod
    def metadata(self) -> ProviderMetadata:
        """Static identity/capability/verification facts."""

    @abstractmethod
    def available(self) -> tuple[bool, str]:
        """Cheap, non-network availability check → (ok, reason).

        Must never perform I/O: credentials presence + configuration
        sanity only. Real reachability is established by calls or an
        explicit ``check_health()``.
        """

    @abstractmethod
    def check_health(self) -> ProviderHealth:
        """Explicit health probe (may perform one lightweight request)."""

    @abstractmethod
    def complete(self, request: ChatRequest) -> ProviderResponse:
        """Synchronous completion."""

    @abstractmethod
    def stream(self, request: ChatRequest) -> Iterator[StreamChunk]:
        """Streaming completion (requires ``stream=True`` semantics)."""

    def close(self) -> None:
        """Release connections/resources (idempotent)."""

    # -- helpers ---------------------------------------------------------
    def supports(self, cap: ProviderCapability) -> bool:
        return cap in self.metadata.capabilities

    def default_price_card(self, model: str) -> dict[str, float | None]:
        m = self.metadata.model(model)
        if m is None:
            return {}
        return {
            "input_per_mtok": m.input_per_mtok,
            "output_per_mtok": m.output_per_mtok,
            "cached_input_per_mtok": m.cached_input_per_mtok,
        }

    def record_latency(self, latency_ms: float) -> None:
        """Providers may track rolling latency; default no-op."""

    @staticmethod
    def now() -> float:
        return time.time()
