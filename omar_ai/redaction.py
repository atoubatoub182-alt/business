"""Secret redaction for AI payloads, events and logs.

Builds on :mod:`omar_core.redaction` (key-based redaction) and adds
value-based scrubbing for free text — bearer tokens, API keys and
anything shaped like a credential must never reach logs, events or
diagnostics.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

from omar_core.redaction import (
    REDACTED,
    SECRET_KEY_PATTERN,
    is_secret_key,
    redact as _core_redact,
)

#: Value patterns scrubbed out of free text.
_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Authorization headers / bearer tokens
    re.compile(
        r"(?i)\b(bearer|basic|token)\s+[A-Za-z0-9\-._~+/=]{8,}"
    ),
    # OpenAI-style keys: sk-..., sk-proj-...
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b"),
    # Long hex/API-key-looking runs (>= 32 hex chars)
    re.compile(r"\b[0-9a-fA-F]{32,}\b"),
    # AWS-ish access keys
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    # JWTs
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"),
)

#: Exact values (e.g. the live key) that must be replaced anywhere.
_EXACT_SECRETS: list[str] = []


def register_secret(value: str) -> None:
    """Register an exact secret value (e.g. the loaded API key) so it
    is replaced wherever it appears in text payloads."""
    if value and len(value) >= 8 and value not in _EXACT_SECRETS:
        _EXACT_SECRETS.append(value)
        # Keep the list bounded.
        if len(_EXACT_SECRETS) > 32:
            del _EXACT_SECRETS[: len(_EXACT_SECRETS) - 32]


def scrub_text(text: str) -> str:
    """Replace secret-looking values inside free text."""
    if not text:
        return text
    out = text
    for exact in _EXACT_SECRETS:
        if exact in out:
            out = out.replace(exact, REDACTED)
    for pattern in _SECRET_VALUE_PATTERNS:
        out = pattern.sub(REDACTED, out)
    return out


def redact(obj: Any) -> Any:
    """Key-based redaction (core) + value-based scrubbing for strings."""
    redacted = _core_redact(obj)
    return _scrub_values(redacted)


def _scrub_values(obj: Any) -> Any:
    if isinstance(obj, str):
        return scrub_text(obj)
    if isinstance(obj, dict):
        return {k: _scrub_values(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_values(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_scrub_values(v) for v in obj)
    return obj


def contains_secret(obj: Any) -> bool:
    """True when the object still holds something that looks like a
    secret after redaction (i.e. it would have been redacted)."""
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            if is_secret_key(str(key)) and value not in (None, REDACTED):
                return True
            if contains_secret(value):
                return True
        return False
    if isinstance(obj, (list, tuple)):
        return any(contains_secret(v) for v in obj)
    if isinstance(obj, str):
        scrubbed = scrub_text(obj)
        return scrubbed != obj
    return False


__all__ = ["REDACTED", "contains_secret", "redact", "register_secret",
           "scrub_text"]
