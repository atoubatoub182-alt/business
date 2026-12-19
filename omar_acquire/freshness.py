"""Freshness policies and update eligibility per data category.

Different categories update at different speeds — a quarterly
statement is not stale on the same clock as a quote. This module
tracks last successful update, last attempt, next eligible update,
expiration and staleness, and supports conditional / incremental /
manual refresh decisions.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .types import DataCategory

Clock = Callable[[], float]

#: conservative defaults (seconds) — all overridable by config
DEFAULT_MAX_AGE: dict[DataCategory, float] = {
    DataCategory.MARKET_DATA: 900.0,        # quotes: 15 min (delayed ok)
    DataCategory.FUNDAMENTALS: 86_400.0,    # statements: daily
    DataCategory.NEWS: 600.0,               # news: 10 min
    DataCategory.MACRO: 21_600.0,           # macro: 6 h
    DataCategory.CALENDAR: 43_200.0,        # calendar: 12 h
    DataCategory.FILINGS: 3_600.0,          # filings: 1 h
    DataCategory.SHARIAH: 604_800.0,        # weekly
}

#: minimum seconds between attempts for the same cache key
DEFAULT_REFRESH_GAP: dict[DataCategory, float] = {
    DataCategory.MARKET_DATA: 60.0,
    DataCategory.FUNDAMENTALS: 3_600.0,
    DataCategory.NEWS: 120.0,
    DataCategory.MACRO: 1_800.0,
    DataCategory.CALENDAR: 3_600.0,
    DataCategory.FILINGS: 600.0,
    DataCategory.SHARIAH: 21_600.0,
}


@dataclass(frozen=True)
class FreshnessPolicy:
    category: DataCategory
    max_age_seconds: float
    refresh_gap_seconds: float
    #: incremental refresh supported (only fetch what's missing)
    supports_incremental: bool = True
    #: treat data as expired after this many seconds regardless of checks
    expire_after_seconds: float | None = None

    @classmethod
    def for_category(
        cls, category: DataCategory, overrides: Mapping[str, Any] | None = None
    ) -> "FreshnessPolicy":
        ov = dict(overrides or {})
        max_age = float(ov.get("max_age_seconds", DEFAULT_MAX_AGE[category]))
        gap = float(
            ov.get("refresh_gap_seconds", DEFAULT_REFRESH_GAP[category])
        )
        return cls(
            category=category,
            max_age_seconds=max_age,
            refresh_gap_seconds=gap,
            supports_incremental=bool(
                ov.get("supports_incremental", True)
            ),
            expire_after_seconds=(
                float(ov["expire_after_seconds"])
                if ov.get("expire_after_seconds") is not None
                else None
            ),
        )


@dataclass
class FreshnessState:
    last_success_at: float | None = None
    last_attempt_at: float | None = None
    last_status: str = ""           # ok|error|stale|manual
    last_error: str = ""
    next_eligible_at: float | None = None
    last_record_ts: float | None = None   # newest data timestamp seen

    def as_dict(self) -> dict[str, Any]:
        return {
            "last_success_at": self.last_success_at,
            "last_attempt_at": self.last_attempt_at,
            "last_status": self.last_status,
            "last_error": self.last_error,
            "next_eligible_at": self.next_eligible_at,
            "last_record_ts": self.last_record_ts,
        }


class FreshnessTracker:
    """Per-key freshness state with policy-driven decisions."""

    def __init__(self, *, clock: Clock = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._states: dict[str, FreshnessState] = {}
        self._policies: dict[DataCategory, FreshnessPolicy] = {}

    # -- policies ----------------------------------------------------------
    def set_policy(self, policy: FreshnessPolicy) -> None:
        with self._lock:
            self._policies[policy.category] = policy

    def policy(self, category: DataCategory) -> FreshnessPolicy:
        with self._lock:
            if category not in self._policies:
                self._policies[category] = FreshnessPolicy.for_category(
                    category
                )
            return self._policies[category]

    # -- keys --------------------------------------------------------------
    @staticmethod
    def make_key(category: DataCategory, subject: str) -> str:
        return f"{category.value}:{subject}"

    def state(self, key: str) -> FreshnessState:
        with self._lock:
            return self._states.setdefault(key, FreshnessState())

    # -- recording ---------------------------------------------------------
    def record_attempt(self, key: str, *, status: str,
                       error: str = "") -> None:
        with self._lock:
            st = self._states.setdefault(key, FreshnessState())
            st.last_attempt_at = self._clock()
            st.last_status = status
            st.last_error = error[:500]

    def record_success(
        self, key: str, *, newest_record_ts: float | None = None
    ) -> None:
        with self._lock:
            now = self._clock()
            st = self._states.setdefault(key, FreshnessState())
            st.last_success_at = now
            st.last_status = "ok"
            st.last_error = ""
            if newest_record_ts is not None:
                st.last_record_ts = newest_record_ts

    def mark_stale(self, key: str) -> None:
        with self._lock:
            st = self._states.setdefault(key, FreshnessState())
            st.last_status = "stale"

    # -- decisions ---------------------------------------------------------
    def is_stale(self, key: str, *, category: DataCategory) -> bool:
        pol = self.policy(category)
        with self._lock:
            st = self._states.get(key)
            if st is None or st.last_success_at is None:
                return True                      # never fetched => stale
            now = self._clock()
            if (
                pol.expire_after_seconds is not None
                and st.last_record_ts is not None
                and (now - st.last_record_ts) > pol.expire_after_seconds
            ):
                return True
            return (now - st.last_success_at) > pol.max_age_seconds

    def should_refresh(
        self,
        key: str,
        *,
        category: DataCategory,
        force: bool = False,
    ) -> bool:
        """Conditional refresh gate: stale AND past the refresh gap,
        or forced (manual refresh)."""
        if force:
            return True
        pol = self.policy(category)
        with self._lock:
            st = self._states.get(key)
            if st is None or st.last_success_at is None:
                return True
            now = self._clock()
            if (now - st.last_success_at) <= pol.max_age_seconds:
                return False                      # still fresh
            if st.next_eligible_at is not None and now < st.next_eligible_at:
                return False                      # cooling down
            return True

    def next_eligible(self, key: str, *, category: DataCategory) -> float | None:
        with self._lock:
            st = self._states.get(key)
            if st is None:
                return None
            return st.next_eligible_at

    def arm_refresh_gap(self, key: str, *, category: DataCategory) -> None:
        """After an attempt, block re-attempts for the policy gap."""
        pol = self.policy(category)
        with self._lock:
            st = self._states.setdefault(key, FreshnessState())
            st.next_eligible_at = self._clock() + pol.refresh_gap_seconds

    def stale_keys(self) -> list[tuple[str, DataCategory]]:
        out: list[tuple[str, DataCategory]] = []
        with self._lock:
            for key in list(self._states):
                try:
                    cat = DataCategory(key.split(":", 1)[0])
                except ValueError:
                    continue
                if self.is_stale(key, category=cat):
                    out.append((key, cat))
        return sorted(out)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "policies": {
                    cat.value: {
                        "max_age_seconds": p.max_age_seconds,
                        "refresh_gap_seconds": p.refresh_gap_seconds,
                        "supports_incremental": p.supports_incremental,
                    }
                    for cat, p in self._policies.items()
                },
                "states": {k: st.as_dict() for k, st in self._states.items()},
            }


__all__ = [
    "FreshnessPolicy",
    "FreshnessState",
    "FreshnessTracker",
    "DEFAULT_MAX_AGE",
    "DEFAULT_REFRESH_GAP",
]
