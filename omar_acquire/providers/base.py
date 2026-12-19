"""DataProvider ABC + metadata/capability/lifecycle model.

Honesty rules enforced here:

* a class existing means only ``IMPLEMENTED`` — ``CONFIGURED``,
  ``CONNECTED``, ``OPERATIONAL`` require real evidence;
* capability-based discovery: callers ask for a data category and the
  registry returns providers that both declare and can serve it;
* every transport/HTTP/parse failure is normalized into the typed
  ``omar_acquire.errors`` hierarchy.
"""

from __future__ import annotations

import abc
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from ..errors import (
    AcquireError,
    ProviderAuthenticationError,
    ProviderCapabilityError,
    ProviderHttpError,
    ProviderNotConfiguredError,
    ProviderProtocolError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderTransportError,
    RequestValidationError,
)
from ..http import HttpResponse, SafeHttpClient
from ..security import CredentialLoader
from ..types import (
    AssetClass,
    AuthRequirement,
    DataCategory,
    DataLatency,
    Frequency,
    ProviderAvailability,
    ProviderHealth,
    ProviderResult,
    ProviderStatus,
    RateLimitSpec,
    RawRecord,
    SourceMeta,
    VerificationInfo,
)


@dataclass(frozen=True)
class ProviderCapabilities:
    """What a provider can actually serve."""

    asset_classes: frozenset[AssetClass] = frozenset()
    data_categories: frozenset[DataCategory] = frozenset()
    intervals: frozenset[str] = frozenset()
    historical: bool = False
    realtime: bool = False
    latency: DataLatency = DataLatency.UNKNOWN
    update_frequency: Frequency = Frequency.DAILY
    supports_batch: bool = False
    supports_incremental: bool = False

    def serves(
        self,
        *,
        category: DataCategory | None = None,
        asset_class: AssetClass | None = None,
    ) -> bool:
        if category is not None and category not in self.data_categories:
            return False
        if asset_class is not None and asset_class not in self.asset_classes:
            return False
        return True

    def as_dict(self) -> dict[str, Any]:
        return {
            "asset_classes": sorted(a.value for a in self.asset_classes),
            "data_categories": sorted(c.value for c in self.data_categories),
            "intervals": sorted(self.intervals),
            "historical": self.historical,
            "realtime": self.realtime,
            "latency": self.latency.value,
            "update_frequency": self.update_frequency.value,
            "supports_batch": self.supports_batch,
            "supports_incremental": self.supports_incremental,
        }


@dataclass(frozen=True)
class ProviderMetadata:
    provider_id: str
    name: str
    version: str = "1.0.0"
    description: str = ""
    capabilities: ProviderCapabilities = field(
        default_factory=ProviderCapabilities
    )
    auth: AuthRequirement = AuthRequirement.NONE
    auth_env_var: str = ""
    rate_limit: RateLimitSpec = field(
        default_factory=lambda: RateLimitSpec(
            requests=3, per_seconds=1.0, daily_limit=300, concurrency=2,
            documented=False,
            note="conservative default; not a documented provider limit",
        )
    )
    licensing: str = ""
    limitations: tuple[str, ...] = ()
    verification: VerificationInfo = field(default_factory=VerificationInfo)
    homepage: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "capabilities": self.capabilities.as_dict(),
            "auth": self.auth.value,
            "auth_env_var": self.auth_env_var,
            "rate_limit": {
                "requests": self.rate_limit.requests,
                "per_seconds": self.rate_limit.per_seconds,
                "daily_limit": self.rate_limit.daily_limit,
                "concurrency": self.rate_limit.concurrency,
                "documented": self.rate_limit.documented,
                "note": self.rate_limit.note,
            },
            "licensing": self.licensing,
            "limitations": list(self.limitations),
            "verification": self.verification.as_dict(),
            "homepage": self.homepage,
        }


@dataclass
class ProviderConfiguration:
    """Runtime configuration for one provider instance."""

    enabled: bool = True
    api_key_env: str = ""
    extra_headers: dict[str, str] = field(default_factory=dict)
    timeout: float = 10.0
    max_bytes: int = 5_000_000
    base_url: str = ""                # optional override (tests/docs)
    rate_limit: RateLimitSpec | None = None
    options: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_config(cls, data: Mapping[str, Any]) -> "ProviderConfiguration":
        rl = None
        if isinstance(data.get("rate_limit"), Mapping):
            from ..types import RateLimitSpec as _RL

            rl = _RL(
                requests=int(data["rate_limit"].get("requests", 5)),
                per_seconds=float(
                    data["rate_limit"].get("per_seconds", 1.0)
                ),
                daily_limit=int(
                    data["rate_limit"].get("daily_limit", 500)
                ),
                concurrency=int(
                    data["rate_limit"].get("concurrency", 2)
                ),
                documented=False,
                note="configured override",
            )
        return cls(
            enabled=bool(data.get("enabled", True)),
            api_key_env=str(data.get("api_key_env", "")),
            extra_headers=dict(data.get("extra_headers") or {}),
            timeout=float(data.get("timeout", 10.0)),
            max_bytes=int(data.get("max_bytes", 5_000_000)),
            base_url=str(data.get("base_url", "")),
            rate_limit=rl,
            options=dict(data.get("options") or {}),
        )


class ProviderLifecycle(abc.ABC):
    """Start/stop hooks — providers hold no threads by default."""

    def start(self) -> None:  # noqa: B027 - optional hook
        pass

    def stop(self) -> None:  # noqa: B027 - optional hook
        pass


class DataProvider(ProviderLifecycle, abc.ABC):
    """Base class every connector implements."""

    metadata: ProviderMetadata  # class attribute, required

    def __init__(
        self,
        config: ProviderConfiguration | None = None,
        *,
        http: SafeHttpClient | None = None,
        credentials: CredentialLoader | None = None,
    ) -> None:
        self.config = config or ProviderConfiguration()
        self._credentials = credentials or CredentialLoader()
        self._http = http
        self._health = ProviderHealth(status=ProviderStatus.IMPLEMENTED)
        self._started = False

    # -- identity ----------------------------------------------------------
    @property
    def provider_id(self) -> str:
        return self.metadata.provider_id

    # -- configuration / auth ---------------------------------------------
    @property
    def is_configured(self) -> bool:
        """Credentials (if any) present and provider enabled."""
        if not self.config.enabled:
            return False
        if self.metadata.auth is AuthRequirement.NONE:
            return True
        env = self.config.api_key_env or self.metadata.auth_env_var
        return bool(env and self._credentials.get(env))

    def require_configured(self) -> None:
        if not self.config.enabled:
            raise ProviderNotConfiguredError(
                "provider is disabled by configuration",
                context={"provider_id": self.provider_id},
            )
        if self.metadata.auth is AuthRequirement.ENV_KEY and not self.is_configured:
            env = self.config.api_key_env or self.metadata.auth_env_var
            raise ProviderNotConfiguredError(
                "provider requires an API key",
                context={
                    "provider_id": self.provider_id,
                    "env_var": env or self.metadata.auth_env_var,
                },
            )

    # -- status ------------------------------------------------------------
    @property
    def health(self) -> ProviderHealth:
        return self._health

    def availability(self) -> ProviderAvailability:
        reasons: list[str] = []
        if not self.config.enabled:
            reasons.append("disabled by configuration")
            status = ProviderStatus.UNAVAILABLE
        elif self.metadata.auth is AuthRequirement.ENV_KEY and not self.is_configured:
            reasons.append(
                f"credential missing "
                f"{self.config.api_key_env or self.metadata.auth_env_var}")
            status = ProviderStatus.IMPLEMENTED
        else:
            status = ProviderStatus.CONFIGURED
        # a provider that succeeded before stays ranked by health
        if self._health.consecutive_failures >= 3:
            reasons.append("consecutive failures >= 3")
            status = ProviderStatus.DEGRADED
        if self._health.status is ProviderStatus.OPERATIONAL and not reasons:
            status = ProviderStatus.OPERATIONAL
        return ProviderAvailability(
            provider_id=self.provider_id,
            usable=not reasons,
            status=status,
            reasons=tuple(reasons),
        )

    def record_success(self, *, latency_ms: float = 0.0) -> None:
        now = time.time()
        self._health = ProviderHealth(
            status=ProviderStatus.OPERATIONAL,
            last_error="",
            last_success_at=now,
            last_attempt_at=now,
            consecutive_failures=0,
            total_requests=self._health.total_requests + 1,
            total_failures=self._health.total_failures,
        )
        self._last_latency_ms = latency_ms

    def note_latency(self, latency_ms: float) -> None:
        """Attach measured latency when success was already recorded
        during the call (avoids double-counting total_requests)."""
        self._last_latency_ms = latency_ms

    def record_failure(self, error: str) -> None:
        now = time.time()
        failures = self._health.consecutive_failures + 1
        status = (
            ProviderStatus.DEGRADED if failures < 5
            else ProviderStatus.UNAVAILABLE
        )
        if self._health.status is ProviderStatus.UNVERIFIED:
            status = ProviderStatus.UNVERIFIED
        self._health = ProviderHealth(
            status=status,
            last_error=error[:300],
            last_success_at=self._health.last_success_at,
            last_attempt_at=now,
            consecutive_failures=failures,
            total_requests=self._health.total_requests + 1,
            total_failures=self._health.total_failures + 1,
        )

    def mark_unverified(self, note: str = "") -> None:
        self._health = ProviderHealth(
            status=ProviderStatus.UNVERIFIED,
            last_error=note or self._health.last_error,
            last_success_at=self._health.last_success_at,
            last_attempt_at=self._health.last_attempt_at,
            consecutive_failures=self._health.consecutive_failures,
            total_requests=self._health.total_requests,
            total_failures=self._health.total_failures,
        )

    # -- http --------------------------------------------------------------
    @property
    def http(self) -> SafeHttpClient:
        if self._http is None:
            raise ProviderCapabilityError(
                "provider has no HTTP client bound",
                context={"provider_id": self.provider_id},
            )
        return self._http

    # -- capabilities (default: unsupported) --------------------------------
    def get_quotes(self, instruments: Sequence[Any]) -> ProviderResult:
        raise self._unsupported("market_data:quotes")

    def get_ohlcv(
        self, instrument: Any, *, start: str, end: str, interval: str
    ) -> ProviderResult:
        raise self._unsupported("market_data:ohlcv")

    def get_close_series(
        self, instrument: Any, *, start: str, end: str
    ) -> ProviderResult:
        raise self._unsupported("market_data:close_series")

    def get_company_profile(self, instrument: Any) -> ProviderResult:
        raise self._unsupported("fundamentals:profile")

    def get_financial_statements(self, instrument: Any) -> ProviderResult:
        raise self._unsupported("fundamentals:statements")

    def get_news(self, query: Mapping[str, Any]) -> ProviderResult:
        raise self._unsupported("news")

    def get_macro_series(
        self, indicator: str, *, geography: str, start: str, end: str
    ) -> ProviderResult:
        raise self._unsupported("macro:series")

    def get_economic_calendar(
        self, *, start: str, end: str, geography: str = ""
    ) -> ProviderResult:
        raise self._unsupported("calendar")

    def get_filings(self, instrument: Any) -> ProviderResult:
        raise self._unsupported("filings")

    def get_shariah_inputs(self, instrument: Any) -> ProviderResult:
        raise self._unsupported("shariah")

    def _unsupported(self, what: str) -> ProviderCapabilityError:
        return ProviderCapabilityError(
            "provider does not support this capability",
            context={"provider_id": self.provider_id, "capability": what},
        )

    # -- result helper ------------------------------------------------------
    def _result(
        self,
        records: Sequence[RawRecord],
        *,
        source_ref: str,
        original_timestamp: str = "",
        latency_ms: float = 0.0,
        data_latency: DataLatency | None = None,
        attribution: str = "",
        fetched_at: datetime_utc | None = None,
    ) -> ProviderResult:
        from datetime import datetime, timezone

        now = fetched_at or datetime.now(timezone.utc)
        return ProviderResult(
            records=tuple(records),
            source=SourceMeta(
                provider_id=self.provider_id,
                source_ref=source_ref,
                retrieved_at=now.isoformat(),
                original_timestamp=original_timestamp,
                latency_ms=latency_ms,
                data_latency=data_latency
                or self.metadata.capabilities.latency,
                attribution=attribution
                or self.metadata.licensing[:120],
            ),
        )


# typing alias used above
from datetime import datetime as datetime_utc  # noqa: E402


# ---------------------------------------------------- error normalization --

def normalize_provider_error(
    exc: BaseException,
    *,
    provider_id: str,
    url: str = "",
) -> AcquireError:
    """Map transport/HTTP/parse failures to the typed hierarchy."""
    if isinstance(exc, AcquireError):
        if "provider_id" not in (exc.context or {}):
            exc.context = {**(exc.context or {}), "provider_id": provider_id}
        return exc
    if isinstance(exc, ProviderHttpError):
        return exc
    from ..http import _redact_url

    ctx = {"provider_id": provider_id}
    if url:
        ctx["url"] = _redact_url(url)
    if isinstance(exc, TimeoutError):
        return ProviderTimeoutError(str(exc), context=ctx)
    if isinstance(exc, OSError):
        return ProviderTransportError(
            f"transport failure: {type(exc).__name__}", context=ctx
        )
    if isinstance(exc, (ValueError, KeyError, TypeError)):
        return ProviderProtocolError(
            f"unexpected response shape: {type(exc).__name__}: {exc}",
            context=ctx,
        )
    return AcquireError(
        f"provider call failed: {type(exc).__name__}: {exc}",
        code="PROVIDER_CALL_FAILED",
        context=ctx,
    )


def classify_http_status(
    resp: HttpResponse, *, provider_id: str, url: str
) -> None:
    """Raise the right typed error for non-2xx responses."""
    if 200 <= resp.status < 300:
        return
    from ..http import _redact_url

    ctx = {"provider_id": provider_id, "url": _redact_url(url),
           "status": resp.status}
    retry_after = _parse_retry_after(resp.headers.get("retry-after"))
    body_hint = resp.text[:200]
    if resp.status == 429:
        raise ProviderRateLimitError(
            "provider rate limited",
            status=429, retry_after=retry_after, context=ctx,
        )
    if resp.status in (401, 403):
        raise ProviderAuthenticationError(
            f"authentication rejected (HTTP {resp.status})",
            status=resp.status, context=ctx,
        )
    if resp.status >= 500:
        raise ProviderHttpError(
            f"provider server error (HTTP {resp.status})",
            status=resp.status, retry_after=retry_after, context=ctx,
        )
    raise ProviderHttpError(
        f"provider request failed (HTTP {resp.status}): {body_hint}",
        status=resp.status, context=ctx,
    )


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    from email.utils import parsedate_to_datetime

    try:
        dt = parsedate_to_datetime(value)
        return max(0.0, dt.timestamp() - time.time())
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "ProviderCapabilities",
    "ProviderMetadata",
    "ProviderConfiguration",
    "ProviderLifecycle",
    "DataProvider",
    "normalize_provider_error",
    "classify_http_status",
]
