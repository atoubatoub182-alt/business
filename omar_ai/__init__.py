"""OMAR AI Intelligence Core — provider architecture, routing, prompts,
context, structured outputs, cost controls, reliability, caching,
multi-model orchestration and observability, built on omar_core.

Quickstart (module integration)::

    from omar_core import CoreEngine, DependencySpec
    from omar_ai import AIIntelligenceModule, ChatRequest

    engine = CoreEngine({"modules": {"ai.intelligence": {
        "providers": [{"id": "astra", "kind": "astra"}],
        "budget": {"global_limit_usd": 600.0, "daily_limit_usd": 20.0},
    }}})
    engine.register_module(AIIntelligenceModule())
    engine.start()
    inference = engine.resolve("ai.inference")
    result = inference.complete(ChatRequest.of("hello"))

Service ids: ai.inference, ai.providers, ai.router, ai.prompts,
ai.context, ai.budget, ai.cache, ai.monitor, ai.orchestration.
"""

from .cache import CachePolicy, ResponseCache
from .context import ContextManager, ContextPolicy, ContextSelection
from .cost import ASTRA_PRICES, BudgetConfig, BudgetController
from .errors import (
    AIConfigurationError,
    AIError,
    AIStateError,
    BudgetError,
    BudgetExceededError,
    BudgetStoppedError,
    ContextError,
    ContextExpiredError,
    ContextIsolationError,
    DuplicateProviderError,
    FallbackExhaustedError,
    NoCandidateError,
    PipelineLoopError,
    PromptError,
    PromptSizeError,
    PromptValidationError,
    ProviderAuthenticationError,
    ProviderError,
    ProviderNotFoundError,
    ProviderProtocolError,
    ProviderRateLimitError,
    ProviderServerError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RequestCancelledError,
    RequestLimitError,
    RoleNotAssignedError,
    RoutingError,
    SchemaValidationError,
    StructuredOutputError,
    TransportError,
    ai_error_from_status,
)
from .module import AIIntelligenceModule, SERVICE_IDS
from .observability import AIMonitor, RequestLog
from .orchestration import (
    CollaborationOrchestrator,
    ModelRole,
    PipelineBudget,
    RoleAssignment,
    ValidationOutcome,
)
from .prompts import (
    EXTERNAL_CLOSE,
    EXTERNAL_OPEN,
    PromptManager,
    PromptTemplate,
    RenderedPrompt,
    UNTRUSTED_RULE,
    VariableSpec,
)
from .providers.base import (
    AIProvider,
    ModelInfo,
    ProviderCapability,
    ProviderMetadata,
    ProviderResponse,
)
from .providers.mock import MockProvider, SlowProvider, scripted_failure
from .providers.registry import ProviderRegistry, build_default_registry
from .providers.astra import AstraProvider
from .redaction import contains_secret, redact
from .reliability import (
    CancellationToken,
    CircuitBreaker,
    RetryPolicy,
)
from .router import ModelRouter, RoutePolicy
from .service import InferenceService, StreamHandle
from .structured import OutputParser, extract_json, validate_json_schema
from .tokens import estimate_messages, estimate_tokens
from .types import (
    AIResult,
    ChatRequest,
    Complexity,
    CostEstimate,
    Message,
    PriceCard,
    QualityTier,
    RouteDecision,
    Role,
    StreamChunk,
    StructuredResult,
    TaskType,
    Usage,
    UsageSource,
)

__version__ = "1.2.0"
__all__ = [
    "__version__",
    # module & services
    "AIIntelligenceModule",
    "SERVICE_IDS",
    "InferenceService",
    "StreamHandle",
    # types
    "AIResult",
    "ChatRequest",
    "Complexity",
    "CostEstimate",
    "Message",
    "PriceCard",
    "QualityTier",
    "RouteDecision",
    "Role",
    "StreamChunk",
    "StructuredResult",
    "TaskType",
    "Usage",
    "UsageSource",
    # providers
    "AIProvider",
    "AstraProvider",
    "MockProvider",
    "SlowProvider",
    "scripted_failure",
    "ModelInfo",
    "ProviderCapability",
    "ProviderMetadata",
    "ProviderResponse",
    "ProviderRegistry",
    "build_default_registry",
    # routing / prompts / context / structured
    "ModelRouter",
    "RoutePolicy",
    "PromptManager",
    "PromptTemplate",
    "RenderedPrompt",
    "VariableSpec",
    "ContextManager",
    "ContextPolicy",
    "ContextSelection",
    "OutputParser",
    "extract_json",
    "validate_json_schema",
    # cost / tokens
    "ASTRA_PRICES",
    "BudgetConfig",
    "BudgetController",
    "estimate_messages",
    "estimate_tokens",
    # reliability / cache
    "CancellationToken",
    "CircuitBreaker",
    "RetryPolicy",
    "CachePolicy",
    "ResponseCache",
    # orchestration / observability
    "CollaborationOrchestrator",
    "ModelRole",
    "PipelineBudget",
    "RoleAssignment",
    "ValidationOutcome",
    "AIMonitor",
    "RequestLog",
    # security
    "redact",
    "contains_secret",
    # errors
    "AIError",
    "AIStateError",
    "AIConfigurationError",
    "ProviderError",
    "ProviderUnavailableError",
    "ProviderAuthenticationError",
    "ProviderRateLimitError",
    "ProviderServerError",
    "ProviderTimeoutError",
    "ProviderProtocolError",
    "ProviderNotFoundError",
    "DuplicateProviderError",
    "RequestCancelledError",
    "TransportError",
    "BudgetError",
    "BudgetExceededError",
    "BudgetStoppedError",
    "RequestLimitError",
    "RoutingError",
    "NoCandidateError",
    "FallbackExhaustedError",
    "StructuredOutputError",
    "SchemaValidationError",
    "ContextError",
    "ContextIsolationError",
    "ContextExpiredError",
    "PromptError",
    "PromptValidationError",
    "PromptSizeError",
    "RoleNotAssignedError",
    "PipelineLoopError",
    "ai_error_from_status",
]
