"""Secret redaction helpers for configuration, diagnostics and health output.

Any mapping that may contain credentials is passed through
:func:`redact` before it leaves the core (diagnostics snapshots,
health reports, error context echoing).  Keys matching
:data:`SECRET_KEY_PATTERN` have their values replaced with
``***REDACTED***``; nested structures are redacted recursively.
"""

from __future__ import annotations

import re
from typing import Any, Mapping

REDACTED = "***REDACTED***"

#: Keys considered sensitive regardless of nesting depth.
SECRET_KEY_PATTERN = re.compile(
    r"(pass(word|wd)?|secret|token|api[_-]?key|access[_-]?key|credential|"
    r"private[_-]?key|signing[_-]?key|encryption[_-]?key|auth|signature|session)",
    re.IGNORECASE,
)


def is_secret_key(key: str) -> bool:
    return bool(SECRET_KEY_PATTERN.search(str(key)))


def redact(obj: Any) -> Any:
    """Return a redacted deep copy of ``obj`` (mappings, sequences, scalars)."""
    if isinstance(obj, Mapping):
        out: dict[str, Any] = {}
        for key, value in obj.items():
            if is_secret_key(str(key)):
                out[str(key)] = REDACTED if value is not None else None
            else:
                out[str(key)] = redact(value)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return repr(obj)
