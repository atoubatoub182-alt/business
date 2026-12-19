"""Typed error hierarchy for the Data Acquisition Engine.

Every failure that crosses a provider boundary is normalized into one
of these errors (see ``providers.base.normalize_provider_error``) so
callers never have to interpret urllib/HTTP/parse details.
"""

from __future__ import annotations

from typing import Any

from omar_core.errors import OmarError


class AcquireError(OmarError):
    """Base class for all acquisition errors."""

    code = "ACQUIRE_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, context=context)
        if code:
            self.code = code


# -- provider lifecycle / availability ------------------------------------

class ProviderNotFoundError(AcquireError):
    code = "PROVIDER_NOT_FOUND"


class ProviderNotConfiguredError(AcquireError):
    """The provider needs configuration (e.g. an API key env var)."""

    code = "PROVIDER_NOT_CONFIGURED"


class ProviderUnavailableError(AcquireError):
    """Provider disabled, circuit open or otherwise unusable now."""

    code = "PROVIDER_UNAVAILABLE"


class ProviderCapabilityError(AcquireError):
    """The provider does not support the requested data category."""

    code = "PROVIDER_CAPABILITY"


# -- transport / protocol ---------------------------------------------------

class ProviderTransportError(AcquireError):
    """Network-level failure (DNS, connection, TLS)."""

    code = "PROVIDER_TRANSPORT"


class ProviderTimeoutError(AcquireError):
    code = "PROVIDER_TIMEOUT"


class ProviderHttpError(AcquireError):
    """Non-2xx HTTP response, after status-specific normalization."""

    code = "PROVIDER_HTTP"

    def __init__(
        self,
        message: str,
        *,
        status: int,
        retry_after: float | None = None,
        code: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        ctx = dict(context or {})
        ctx["status"] = status
        if retry_after is not None:
            ctx["retry_after_seconds"] = retry_after
        super().__init__(message, code=code, context=ctx)
        self.status = status
        self.retry_after = retry_after


class ProviderRateLimitError(ProviderHttpError):
    """Provider throttling (HTTP 429 or documented quota)."""

    code = "PROVIDER_RATE_LIMIT"


class ProviderAuthenticationError(ProviderHttpError):
    """Credentials rejected (HTTP 401/403)."""

    code = "PROVIDER_AUTH"


class ProviderProtocolError(AcquireError):
    """Response shape/parse failure — the provider spoke unexpectedly."""

    code = "PROVIDER_PROTOCOL"


class ProviderQuotaExceededError(AcquireError):
    """Our own daily/global request quota is exhausted."""

    code = "PROVIDER_QUOTA"


class EmergencyStopError(AcquireError):
    code = "EMERGENCY_STOP"


# -- request / data level ---------------------------------------------------

class RequestValidationError(AcquireError):
    code = "REQUEST_INVALID"


class InstrumentNotFoundError(AcquireError):
    code = "INSTRUMENT_NOT_FOUND"


class InstrumentAmbiguityError(AcquireError):
    """Symbol exists for several exchanges — caller must disambiguate."""

    code = "INSTRUMENT_AMBIGUOUS"


class NormalizationError(AcquireError):
    """Raw provider data could not be normalized honestly."""

    code = "NORMALIZATION_FAILED"


class QualityError(AcquireError):
    code = "QUALITY_FAILED"


class AcquisitionCancelledError(AcquireError):
    code = "ACQUISITION_CANCELLED"


class AcquisitionTimeoutError(AcquireError):
    code = "ACQUISITION_TIMEOUT"


# -- security ---------------------------------------------------------------

class UnsafeURLError(AcquireError):
    """Blocked by URL safety policy (scheme, host, redirect, SSRF)."""

    code = "UNSAFE_URL"


class ResponseTooLargeError(AcquireError):
    code = "RESPONSE_TOO_LARGE"


# -- integration ------------------------------------------------------------

class AcquisitionDependencyError(AcquireError):
    """Required sibling service (e.g. data layer) is missing."""

    code = "ACQUISITION_DEPENDENCY"


__all__ = [
    "AcquireError",
    "ProviderNotFoundError",
    "ProviderNotConfiguredError",
    "ProviderUnavailableError",
    "ProviderCapabilityError",
    "ProviderTransportError",
    "ProviderTimeoutError",
    "ProviderHttpError",
    "ProviderRateLimitError",
    "ProviderAuthenticationError",
    "ProviderProtocolError",
    "ProviderQuotaExceededError",
    "EmergencyStopError",
    "RequestValidationError",
    "InstrumentNotFoundError",
    "InstrumentAmbiguityError",
    "NormalizationError",
    "QualityError",
    "AcquisitionCancelledError",
    "AcquisitionTimeoutError",
    "UnsafeURLError",
    "ResponseTooLargeError",
    "AcquisitionDependencyError",
]
