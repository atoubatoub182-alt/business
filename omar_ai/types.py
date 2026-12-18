"""Core data types for the AI Intelligence Core.

Everything is immutable dataclasses (or frozen mappings) so requests and
responses can be safely shared across threads, cached and logged.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping


class Role(str, Enum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True)
class Message:
    """A single chat message."""

    role: Role
    content: str
    name: str | None = None

    @classmethod
    def system(cls, content: str) -> "Message":
        return cls(role=Role.SYSTEM, content=content)

    @classmethod
    def user(cls, content: str) -> "Message":
        return cls(role=Role.USER, content=content)

    @classmethod
    def assistant(cls, content: str) -> "Message":
        return cls(role=Role.ASSISTANT, content=content)

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"role": self.role.value, "content": self.content}
        if self.name:
            d["name"] = self.name
        return d


class TaskType(str, Enum):
    CLASSIFY = "classify"
    EXTRACT = "extract"
    SUMMARIZE = "summarize"
    REASON = "reason"
    CODE = "code"
    RESEARCH = "research"
    VALIDATE = "validate"
    GENERAL = "general"


class Complexity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class QualityTier(str, Enum):
    ECONOMY = "economy"
    STANDARD = "standard"
    PREMIUM = "premium"


class UsageSource(str, Enum):
    ACTUAL = "actual"        # reported by the provider (billing-grade)
    ESTIMATED = "estimated"  # heuristic estimate — NOT billing grade


@dataclass(frozen=True)
class Usage:
    """Token usage for one request."""

    input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0
    source: UsageSource = UsageSource.ESTIMATED

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def is_actual(self) -> bool:
        return self.source is UsageSource.ACTUAL

    def __add__(self, other: "Usage") -> "Usage":
        sources = {self.source, other.source}
        source = UsageSource.ACTUAL if sources == {UsageSource.ACTUAL} else (
            UsageSource.ESTIMATED if UsageSource.ESTIMATED in sources
            else self.source
        )
        # Mixed actual+estimated: mark estimated (conservative).
        if self.source != other.source:
            source = UsageSource.ESTIMATED
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cached_input_tokens=(
                self.cached_input_tokens + other.cached_input_tokens
            ),
            source=source,
        )


@dataclass(frozen=True)
class PriceCard:
    """USD price per 1M tokens. ``None`` fields mean unknown pricing."""

    input_per_mtok: float | None = None
    output_per_mtok: float | None = None
    cached_input_per_mtok: float | None = None

    @property
    def known(self) -> bool:
        return (
            self.input_per_mtok is not None
            and self.output_per_mtok is not None
        )

    def cost_usd(self, usage: Usage) -> float | None:
        """Actual cost if pricing known, else ``None`` (never invents)."""
        if not self.known:
            return None
        cached = min(usage.cached_input_tokens, usage.input_tokens)
        fresh = usage.input_tokens - cached
        cached_rate = (
            self.cached_input_per_mtok
            if self.cached_input_per_mtok is not None
            else self.input_per_mtok
        )
        return (
            fresh * float(self.input_per_mtok)
            + cached * float(cached_rate)
            + usage.output_tokens * float(self.output_per_mtok)
        ) / 1_000_000.0


@dataclass(frozen=True)
class ChatRequest:
    """A unit of inference work flowing through the system."""

    messages: tuple[Message, ...]
    correlation_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    task_type: TaskType = TaskType.GENERAL
    complexity: Complexity = Complexity.MEDIUM
    quality_tier: QualityTier = QualityTier.STANDARD
    # Explicit model selection (bypasses task routing, still validated).
    model: str | None = None
    provider: str | None = None
    # Provider parameters (validated per provider; astra rejects temp/top_p).
    params: Mapping[str, Any] = field(default_factory=dict)
    json_schema: Mapping[str, Any] | None = None
    stream: bool = False
    timeout_seconds: float | None = None
    # Freshness: bypass cache (data must be current).
    require_fresh: bool = False
    # Context isolation namespace (user/conversation scope).
    namespace: str = "default"
    # Free-form metadata for observability (must stay redaction-safe).
    metadata: Mapping[str, Any] = field(default_factory=dict)
    # Cancellation token (threading.Event based; optional).
    cancel_token: Any = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "messages", tuple(self.messages)
        )
        object.__setattr__(self, "params", MappingProxyType(dict(self.params)))
        object.__setattr__(
            self, "metadata", MappingProxyType(dict(self.metadata))
        )
        if not self.messages:
            raise ValueError("ChatRequest requires at least one message")

    @classmethod
    def of(
        cls,
        text: str,
        *,
        system: str = "",
        messages: tuple[Message, ...] | None = None,
        **kwargs: Any,
    ) -> "ChatRequest":
        """Convenience constructor: ``of("hi")`` or explicit ``messages``."""
        if messages is None:
            msgs: list[Message] = []
            if system:
                msgs.append(Message.system(system))
            msgs.append(Message.user(text))
            messages = tuple(msgs)
        return cls(messages=messages, **kwargs)

    @property
    def prompt_text(self) -> str:
        return "\n".join(m.content for m in self.messages)


@dataclass(frozen=True)
class ProviderResponse:
    """Raw provider-level response (before routing/cost decoration)."""

    text: str
    provider_id: str
    model: str
    usage: Usage
    latency_ms: float
    finish_reason: str = "stop"
    structured: Mapping[str, Any] | None = None
    response_id: str = ""
    correlation_id: str = ""
    raw_meta: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class StreamChunk:
    """One streamed delta."""

    delta: str
    index: int = 0
    finished: bool = False
    usage: Usage | None = None


@dataclass(frozen=True)
class RouteDecision:
    """Why a particular model was chosen (and what else was possible)."""

    provider_id: str
    model: str
    quality_tier: QualityTier
    reason: str
    fallback_chain: tuple[tuple[str, str], ...] = ()
    estimated_cost_usd: float | None = None
    degraded: bool = False          # True when executed off the primary
    used_fallback: bool = False
    candidates_considered: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider_id,
            "model": self.model,
            "quality_tier": self.quality_tier.value,
            "reason": self.reason,
            "fallback_chain": [list(f) for f in self.fallback_chain],
            "estimated_cost_usd": self.estimated_cost_usd,
            "degraded": self.degraded,
            "used_fallback": self.used_fallback,
            "candidates_considered": self.candidates_considered,
        }


@dataclass(frozen=True)
class CostEstimate:
    """Pre-flight or post-hoc cost view for one request."""

    usd: float | None                # None = pricing unknown (never invented)
    priced: bool
    usage: Usage
    price_card_known: bool
    note: str = ""


@dataclass(frozen=True)
class AIResult:
    """The complete, audited outcome of an inference request."""

    text: str
    provider_id: str
    model: str
    route: RouteDecision
    usage: Usage
    cost: CostEstimate
    latency_ms: float
    cached: bool
    correlation_id: str
    structured: Mapping[str, Any] | None = None
    warnings: tuple[str, ...] = ()

    def as_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        d: dict[str, Any] = {
            "provider": self.provider_id,
            "model": self.model,
            "route": self.route.as_dict(),
            "usage": {
                "input_tokens": self.usage.input_tokens,
                "output_tokens": self.usage.output_tokens,
                "cached_input_tokens": self.usage.cached_input_tokens,
                "source": self.usage.source.value,
            },
            "cost_usd": self.cost.usd,
            "cost_priced": self.cost.priced,
            "latency_ms": round(self.latency_ms, 3),
            "cached": self.cached,
            "correlation_id": self.correlation_id,
            "warnings": list(self.warnings),
        }
        if include_text:
            d["text"] = self.text
        if self.structured is not None:
            d["structured"] = dict(self.structured)
        return d


@dataclass(frozen=True)
class StructuredResult:
    """Typed intelligence output with explicit uncertainty metadata."""

    data: Mapping[str, Any]
    valid: bool
    confidence: float | None                 # None = not provided (explicit)
    evidence: tuple[str, ...]
    warnings: tuple[str, ...]
    missing: tuple[str, ...]
    uncertainty: str | None                  # explicit uncertainty statement
    raw_text: str
    repaired: bool = False                   # output needed recovery
    schema_errors: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "data": dict(self.data),
            "valid": self.valid,
            "confidence": self.confidence,
            "evidence": list(self.evidence),
            "warnings": list(self.warnings),
            "missing": list(self.missing),
            "uncertainty": self.uncertainty,
            "repaired": self.repaired,
            "schema_errors": list(self.schema_errors),
        }


def now_ms() -> float:
    return time.time() * 1000.0
