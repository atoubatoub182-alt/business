"""Credential handling, input validation and redaction helpers.

Secrets come ONLY from the environment (or an injected mapping for
tests). They are registered with the shared ``omar_ai.redaction``
scrubber so they can never appear in logs/events, and they are never
placed in URLs, payloads or persistent storage.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

from .errors import AcquireError, ProviderNotConfiguredError, RequestValidationError

_ENV_PREFIX = "OMAR_ACQ_"


class CredentialLoader:
    """Environment-based secret loading with in-memory caching.

    ``mapping`` injection exists for tests only; production uses the
    real process environment.
    """

    def __init__(self, mapping: Mapping[str, str] | None = None) -> None:
        self._env = dict(mapping) if mapping is not None else None
        self._cache: dict[str, str] = {}
        self._registered: set[str] = set()

    def _raw(self, name: str) -> str:
        if self._env is not None:
            return self._env.get(name, "")
        return os.environ.get(name, "")

    def get(self, env_var: str, *, required: bool = False,
            provider_id: str = "") -> str:
        if not env_var or not env_var.replace("_", "").isalnum():
            raise RequestValidationError(
                "credential env var name must be alphanumeric/underscore",
                context={"env_var": repr(env_var)},
            )
        value = self._cache.get(env_var)
        if value is None:
            value = self._raw(env_var).strip()
            if value:
                self._cache[env_var] = value
                self._register_secret(value)
        if required and not value:
            raise ProviderNotConfiguredError(
                "provider requires a credential that is not configured",
                context={
                    "env_var": env_var,
                    "provider_id": provider_id,
                    "hint": f"export {env_var}=...",
                },
            )
        return value

    def _register_secret(self, value: str) -> None:
        if value in self._registered or len(value) < 6:
            return
        try:
            from omar_ai.redaction import register_secret

            register_secret(value)
        except Exception:  # noqa: BLE001 - redaction optional at import time
            pass
        self._registered.add(value)

    def configured_env_vars(self) -> list[str]:
        return sorted(self._cache)


def require_nonempty(value: str, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RequestValidationError(
            f"{field} must be a non-empty string",
            context={"field": field},
        )
    return value.strip()


def clamp_int(value: Any, *, field: str, low: int, high: int,
              default: int | None = None) -> int:
    if value is None:
        if default is None:
            raise RequestValidationError(
                f"{field} is required", context={"field": field}
            )
        return default
    try:
        iv = int(value)
    except (TypeError, ValueError) as exc:
        raise RequestValidationError(
            f"{field} must be an integer", context={"field": field}
        ) from exc
    if not (low <= iv <= high):
        raise RequestValidationError(
            f"{field} out of range",
            context={"field": field, "value": iv, "low": low, "high": high},
        )
    return iv


def redact_headers(headers: Mapping[str, str]) -> dict[str, str]:
    """Headers safe for logs/events: auth material always masked."""
    sensitive = ("authorization", "x-api-key", "api-key", "cookie",
                 "x-cg-demo-api-key", "x-cg-pro-api-key", "proxy-authorization")
    out: dict[str, str] = {}
    for k, v in headers.items():
        out[k] = "***REDACTED***" if k.lower() in sensitive else v
    return out


def assert_no_secrets_in_text(text: str, secrets: list[str]) -> None:
    """Guard used before persisting/logging free text."""
    for s in secrets:
        if s and s in text:
            raise AcquireError(
                "refusing to persist text containing a registered secret",
                code="SECRET_LEAK_BLOCKED",
                context={"length": len(s)},
            )


__all__ = [
    "CredentialLoader",
    "require_nonempty",
    "clamp_int",
    "redact_headers",
    "assert_no_secrets_in_text",
    "_ENV_PREFIX",
]
