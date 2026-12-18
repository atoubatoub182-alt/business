"""AI Intelligence Core error hierarchy.

All errors extend :class:`omar_core.errors.OmarError` so they flow
through the core's structured error channel (stable ``code`` +
``context``) while remaining distinguishable for AI-specific handling.
"""

from __future__ import annotations

from typing import Any

from omar_core.errors import OmarError


class AIError(OmarError):
    code = "AI_ERROR"


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------


class ProviderError(AIError):
    code = "PROVIDER_ERROR"


class ProviderUnavailableError(ProviderError):
    code = "PROVIDER_UNAVAILABLE"


class ProviderAuthenticationError(ProviderError):
    code = "PROVIDER_AUTH_FAILED"


class ProviderRateLimitError(ProviderError):
    code = "PROVIDER_RATE_LIMIT"


class ProviderServerError(ProviderError):
    code = "PROVIDER_SERVER_ERROR"


class ProviderTimeoutError(ProviderError):
    code = "PROVIDER_TIMEOUT"


class ProviderProtocolError(ProviderError):
    code = "PROVIDER_PROTOCOL_ERROR"


class ProviderNotFoundError(ProviderError):
    code = "PROVIDER_NOT_FOUND"


class DuplicateProviderError(ProviderError):
    code = "DUPLICATE_PROVIDER"


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


class RoutingError(AIError):
    code = "ROUTING_ERROR"


class NoCandidateError(RoutingError):
    code = "NO_ROUTE_CANDIDATE"


class FallbackExhaustedError(RoutingError):
    code = "FALLBACK_EXHAUSTED"


class RoleNotAssignedError(RoutingError):
    code = "ROLE_NOT_ASSIGNED"


class PipelineLoopError(RoutingError):
    code = "PIPELINE_LOOP"


# ---------------------------------------------------------------------------
# Prompts & context
# ---------------------------------------------------------------------------


class PromptError(AIError):
    code = "PROMPT_ERROR"


class PromptValidationError(PromptError):
    code = "PROMPT_VALIDATION_FAILED"


class PromptSizeError(PromptError):
    code = "PROMPT_SIZE_EXCEEDED"


class ContextError(AIError):
    code = "CONTEXT_ERROR"


class ContextIsolationError(ContextError):
    code = "CONTEXT_ISOLATION_VIOLATION"


class ContextExpiredError(ContextError):
    code = "CONTEXT_EXPIRED"


# ---------------------------------------------------------------------------
# Structured output
# ---------------------------------------------------------------------------


class StructuredOutputError(AIError):
    code = "STRUCTURED_OUTPUT_FAILED"


class SchemaValidationError(StructuredOutputError):
    code = "SCHEMA_VALIDATION_FAILED"


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------


class BudgetError(AIError):
    code = "BUDGET_ERROR"


class BudgetExceededError(BudgetError):
    code = "BUDGET_EXCEEDED"


class BudgetStoppedError(BudgetError):
    code = "BUDGET_EMERGENCY_STOP"


class RequestLimitError(BudgetError):
    code = "REQUEST_LIMIT"


# ---------------------------------------------------------------------------
# Transport / lifecycle
# ---------------------------------------------------------------------------


class TransportError(AIError):
    code = "TRANSPORT_ERROR"


class RequestCancelledError(AIError):
    code = "REQUEST_CANCELLED"


class AIStateError(AIError):
    code = "AI_STATE_ERROR"


class AIConfigurationError(AIError):
    """Invalid AI module/provider configuration."""

    code = "AI_CONFIG_ERROR"


def ai_error_from_status(
    status: int,
    *,
    provider: str,
    correlation_id: str,
    body_snippet: str = "",
    retry_after: float | None = None,
) -> AIError:
    """Normalise an HTTP status into a typed provider error.

    Body snippets are truncated; secrets are never included here (the
    transport strips ``Authorization`` headers before any logging).
    """
    snippet = (body_snippet or "")[:400]
    ctx: dict[str, Any] = {
        "provider": provider,
        "status": status,
        "correlation_id": correlation_id,
        "body": snippet,
    }
    if retry_after is not None:
        ctx["retry_after"] = retry_after
    if status in (401, 403):
        return ProviderAuthenticationError(
            f"{provider}: authentication/authorization failed (HTTP {status})",
            context=ctx,
        )
    if status == 404:
        return ProviderNotFoundError(
            f"{provider}: endpoint or model not found (HTTP 404)",
            context=ctx,
        )
    if status == 408:
        return ProviderTimeoutError(
            f"{provider}: request timeout (HTTP 408)", context=ctx
        )
    if status == 429:
        return ProviderRateLimitError(
            f"{provider}: rate limited (HTTP 429)", context=ctx
        )
    if status == 400 or status == 422:
        return ProviderProtocolError(
            f"{provider}: invalid request (HTTP {status})",
            context={**ctx, "hint": (
                "For gpt-6-astra remove temperature/top_p/logprobs; "
                "reasoning effort must be low|medium|high|xhigh|max"
            )},
        )
    if status >= 500:
        return ProviderServerError(
            f"{provider}: server error (HTTP {status})", context=ctx
        )
    return ProviderError(
        f"{provider}: unexpected HTTP {status}", context=ctx
    )
