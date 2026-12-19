"""Shared tiny helpers for omar_finance (timestamps, ids, hashing)."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:24]}"


def content_hash(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p).encode("utf-8", errors="replace"))
        h.update(b"\x1f")
    return h.hexdigest()[:32]


def parse_iso(value: str | None, *, field: str = "timestamp"
              ) -> datetime | None:
    if value in (None, ""):
        return None
    v = str(value).strip()
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(v)
    except ValueError as exc:
        from .errors import FinanceError
        raise FinanceError(f"{field} is not ISO-8601",
                           context={"field": field,
                                    "value": v[:40]}) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)
