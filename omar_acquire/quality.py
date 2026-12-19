"""Data Quality Engine.

Checks: completeness, validity, freshness, consistency, duplicates,
outliers, timestamps, currency/period consistency, cross-source
comparison and source reliability. Outcomes use the explicit quality
statuses (VERIFIED … UNVERIFIED).

Cross-source rule: agreement never auto-promotes a value to VERIFIED
when sources may share an upstream — competing values are preserved
with provenance and marked CONFLICTED when they disagree beyond
tolerance.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Mapping, Sequence

from .freshness import FreshnessTracker
from .types import DataCategory, QualityStatus

Clock = Callable[[], float]

#: future-timestamp tolerance (seconds) before flagging
FUTURE_SKEW = 120.0


@dataclass(frozen=True)
class CheckResult:
    check: str
    passed: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"check": self.check, "passed": self.passed,
                "detail": self.detail}


@dataclass
class QualityReport:
    status: QualityStatus
    checks: list[CheckResult] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)

    def add(self, check: str, passed: bool, detail: str = "") -> None:
        self.checks.append(CheckResult(check, passed, detail))
        if not passed:
            self.issues.append(f"{check}: {detail}"[:300])

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "checks": [c.as_dict() for c in self.checks],
            "issues": list(self.issues),
        }


def content_hash(payload: Mapping[str, Any]) -> str:
    """Stable SHA-256 over canonical JSON (dedup + provenance)."""
    def _default(o: Any) -> Any:
        if isinstance(o, Decimal):
            return str(o)
        if isinstance(o, datetime):
            return o.isoformat()
        if isinstance(o, (set, frozenset, tuple)):
            return list(o)
        return str(o)

    blob = json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
        default=_default, ensure_ascii=True,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


class QualityEngine:
    """Assess normalized records; track duplicates and conflicts."""

    def __init__(
        self,
        *,
        freshness: FreshnessTracker | None = None,
        clock: Clock = time.time,
        source_reliability: Mapping[str, str] | None = None,
    ) -> None:
        self._freshness = freshness
        self._clock = clock
        self._lock = threading.RLock()
        self._seen: dict[str, str] = {}          # content_hash -> record key
        self._source_reliability = dict(source_reliability or {})
        #: source lineage: provider -> upstream origin (for shared-upstream
        #: detection in cross-source comparison)
        self._origin: dict[str, str] = {}

    def set_source_origin(self, provider_id: str, origin: str) -> None:
        """Declare which upstream a provider reads (e.g. two providers
        both relaying ECB)."""
        with self._lock:
            self._origin[provider_id] = origin

    def source_origin(self, provider_id: str) -> str:
        with self._lock:
            return self._origin.get(provider_id, provider_id)

    def set_reliability(self, provider_id: str, tier: str) -> None:
        with self._lock:
            self._source_reliability[provider_id] = tier

    def reliability(self, provider_id: str) -> str:
        with self._lock:
            return self._source_reliability.get(provider_id, "unrated")

    # -- single-record assessment -----------------------------------------
    def assess(
        self,
        record: Mapping[str, Any],
        *,
        category: DataCategory,
        required_fields: Sequence[str] = (),
        freshness_key: str | None = None,
        previous_values: Sequence[Decimal] = (),
        max_relative_change: float = 0.5,
        duplicate_key: str = "",
    ) -> QualityReport:
        report = QualityReport(status=QualityStatus.VALIDATED)
        payload = dict(record)

        # 1. completeness
        missing = [
            f for f in required_fields
            if payload.get(f) in (None, "", (), {})
        ]
        report.add(
            "completeness",
            not missing,
            "all required present" if not missing else f"missing {missing}",
        )

        # 2. validity: normalization sentinel marks structurally invalid
        invalid = bool(payload.get("_invalid"))
        report.add("validity", not invalid,
                   "sentinel invalid" if invalid else "structurally valid")

        # 3. timestamp plausibility
        ts = _first_ts(payload)
        if ts is not None:
            now = self._clock()
            skew = ts.timestamp() - now if hasattr(ts, "timestamp") else 0
            ok = skew <= FUTURE_SKEW
            report.add(
                "timestamp",
                ok,
                "within skew" if ok else f"future by {skew:.0f}s",
            )

        # 4. numeric ranges (positive prices/volumes where applicable)
        price = payload.get("price") or payload.get("close")
        if isinstance(price, Decimal):
            report.add(
                "positive_value",
                price >= 0,
                "non-negative" if price >= 0 else f"negative {price}",
            )

        # 5. OHLC consistency (when present)
        if all(
            isinstance(payload.get(k), Decimal)
            for k in ("open", "high", "low", "close")
        ):
            o, h, l, c = (payload[k] for k in ("open", "high", "low", "close"))
            ok = l <= h and l <= o and l <= c and h >= o and h >= c
            report.add("ohlc_consistency", ok,
                       "invariants hold" if ok else f"o={o} h={h} l={l} c={c}")

        # 6. currency consistency
        cur = payload.get("currency")
        if cur is not None and cur != "":
            ok = isinstance(cur, str) and len(cur) == 3 and cur.isupper()
            report.add("currency_consistency", ok, str(cur))

        # 7. financial period consistency
        ps, pe = payload.get("period_start"), payload.get("period_end")
        if pe is not None:
            ok = ps is None or ps <= pe
            report.add("period_consistency", ok,
                       "start<=end" if ok else f"{ps} > {pe}")

        # 8. outlier (vs previous observations)
        val = payload.get("price") or payload.get("close") or payload.get(
            "value"
        )
        if isinstance(val, Decimal) and previous_values:
            last = previous_values[-1]
            if last != 0:
                change = abs(float((val - last) / last))
                flagged = change > max_relative_change
                report.add(
                    "outlier",
                    not flagged,
                    "within bounds" if not flagged
                    else f"relative change {change:.2%}",
                )
                if flagged:
                    report.issues.append(
                        f"outlier: {change:.2%} change (flagged, not rewritten)"
                    )

        # 9. freshness
        if self._freshness is not None and freshness_key:
            stale = self._freshness.is_stale(
                freshness_key, category=category
            )
            report.add("freshness", not stale,
                       "fresh" if not stale else "stale")

        # 10. duplicate detection (content hash)
        chash = content_hash(payload.get("raw", payload))
        if duplicate_key:
            with self._lock:
                prior = self._seen.get(duplicate_key)
                is_dup = prior is not None and prior != chash
                if prior is None:
                    self._seen[duplicate_key] = chash
            report.add(
                "duplicate",
                not is_dup,
                "unique content" if not is_dup else "duplicate content",
            )

        # 11. source reliability metadata present
        provider = str(payload.get("provider_id") or "")
        rel = self.reliability(provider) if provider else "unrated"
        report.add("source_reliability", True, rel)

        # status roll-up
        failed = [c for c in report.checks if not c.passed]
        if not report.checks:
            report.status = QualityStatus.UNVERIFIED
        elif any(c.check == "validity" and not c.passed for c in failed):
            report.status = QualityStatus.INVALID
        elif not failed:
            report.status = QualityStatus.VALIDATED
        elif any(c.check == "duplicate" for c in failed):
            report.status = QualityStatus.INVALID
        elif any(c.check in ("completeness",) for c in failed):
            report.status = QualityStatus.INCOMPLETE
        elif any(c.check == "freshness" for c in failed):
            report.status = QualityStatus.STALE
        else:
            report.status = QualityStatus.PARTIALLY_VALIDATED
        return report

    def mark_verified(self, report: QualityReport) -> QualityReport:
        """Promotion to VERIFIED only via explicit human/second-source
        review — never automatic."""
        if report.status in (
            QualityStatus.VALIDATED, QualityStatus.PARTIALLY_VALIDATED
        ):
            report.status = QualityStatus.VERIFIED
        return report

    # -- cross-source comparison ------------------------------------------
    def compare_sources(
        self,
        observations: Sequence[tuple[str, Decimal, Mapping[str, Any]]],
        *,
        tolerance: float = 0.001,
    ) -> dict[str, Any]:
        """Compare the same quantity from multiple sources.

        Returns a conflict report. Values that disagree beyond
        ``tolerance`` produce status CONFLICTED with every competing
        value + provenance preserved. Sources sharing an upstream origin
        are flagged as non-independent (repetition is not verification).
        """
        if len(observations) < 2:
            return {
                "status": QualityStatus.UNVERIFIED.value,
                "conflict": False,
                "independent_sources": len(observations),
                "values": [
                    _obs_dict(src, val, meta) for src, val, meta in observations
                ],
                "note": "fewer than two sources",
            }
        origins = {src: self.source_origin(src) for src, _, _ in observations}
        independent = len(set(origins.values()))
        values = [float(v) for _, v, _ in observations]
        base = values[0]
        spread = (max(values) - min(values)) / abs(base) if base else (
            max(values) - min(values)
        )
        conflict = spread > tolerance
        status = (
            QualityStatus.CONFLICTED if conflict
            else QualityStatus.PARTIALLY_VALIDATED
        )
        if not conflict and independent >= 2:
            status = QualityStatus.VALIDATED
        return {
            "status": status.value,
            "conflict": conflict,
            "spread": spread,
            "tolerance": tolerance,
            "independent_sources": independent,
            "shared_upstream": independent < len(observations),
            "values": [
                {**_obs_dict(src, val, meta), "origin": origins[src]}
                for src, val, meta in observations
            ],
            "note": (
                "sources share an upstream; agreement is NOT verification"
                if independent < len(observations) and not conflict
                else "independent agreement"
                if not conflict
                else "disagreement preserved with provenance"
            ),
        }


def _obs_dict(
    src: str, val: Decimal, meta: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "source": src,
        "value": str(val),
        "retrieved_at": str(meta.get("retrieved_at", "")),
        "source_ref": str(meta.get("source_ref", "")),
    }


def _first_ts(payload: Mapping[str, Any]) -> datetime | None:
    for key in ("ts", "published_at", "filed_at", "period_end",
                "observation_date"):
        v = payload.get(key)
        if isinstance(v, datetime):
            return v
    return None


__all__ = [
    "CheckResult",
    "QualityReport",
    "QualityEngine",
    "content_hash",
    "FUTURE_SKEW",
]
