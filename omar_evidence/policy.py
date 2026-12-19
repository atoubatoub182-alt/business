"""Versioned, documented policies for verification and confidence.

Thresholds are policy data — never hard-coded universal constants —
and every policy carries an explicit version so assessments remain
reproducible when policies evolve.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .errors import PolicyNotFoundError

__all__ = [
    "ConfidencePolicy",
    "VerificationPolicy",
    "EvidencePolicy",
    "EvidencePolicyRegistry",
]

#: Documented default confidence weights (sum to 1.0).  Dimensions
#: with ``None`` values are excluded and the remaining weights are
#: renormalised — missing evidence never silently scores as zero or
#: as perfect.
DEFAULT_CONFIDENCE_WEIGHTS: dict[str, float] = {
    "source_reliability": 0.16,
    "evidence_integrity": 0.14,
    "directness": 0.10,
    "freshness": 0.10,
    "claim_support": 0.18,
    "independent_corroboration": 0.14,
    "contradiction_severity": 0.10,
    "temporal_relevance": 0.08,
}


@dataclass(frozen=True)
class ConfidencePolicy:
    """Explainable confidence: per-dimension values + weighted overall."""

    version: str = "1.0"
    weights: Mapping[str, float] = field(
        default_factory=lambda: dict(DEFAULT_CONFIDENCE_WEIGHTS))
    min_dimensions: int = 3          # below → overall None (exposed)
    dimension_cap: float = 1.0
    round_digits: int = 2            # no false precision

    def weight(self, dimension: str) -> float:
        return float(self.weights.get(dimension, 0.0))

    def overall(self, dimensions: Mapping[str, float | None]
                ) -> float | None:
        num = 0.0
        den = 0.0
        used = 0
        for name, weight in self.weights.items():
            if weight <= 0:
                continue
            value = dimensions.get(name)
            if value is None:
                continue
            num += float(value) * weight
            den += weight
            used += 1
        if used < self.min_dimensions or den <= 0:
            return None
        return round(num / den, self.round_digits)

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "weights": dict(self.weights),
            "min_dimensions": self.min_dimensions,
            "dimension_cap": self.dimension_cap,
            "round_digits": self.round_digits,
            "methodology": (
                "weighted mean over assessed dimensions only; "
                "unassessed dimensions are excluded and weights "
                "renormalised; overall withheld below "
                f"{self.min_dimensions} assessed dimensions"
            ),
        }


@dataclass(frozen=True)
class VerificationPolicy:
    """Deterministic status-assignment rules (documented defaults)."""

    version: str = "1.0"
    #: Minimum admissible supports for SUPPORTED.
    min_support_supported: int = 1
    #: Independent supports required for STRONGLY_SUPPORTED.
    min_support_strong: int = 2
    #: VERIFIED requires at least one authoritative (official+primary)
    #: direct source… or (with verified_requires_independence) that
    #: plus independent corroboration.
    verified_requires_authoritative: bool = True
    verified_requires_independence: bool = True
    #: …and never from model-origin evidence alone.
    verified_never_from_model_only: bool = True
    #: Evidence older than this (days) counts as stale for freshness.
    stale_after_days: int = 30
    #: Evidence with valid_until before as_of counts as expired.
    expire_evidence: bool = True
    #: Value comparison tolerance for decimal equality (relative).
    value_tolerance: float = 0.0001
    #: Partial support when scope/period/freshness gaps exist.
    partial_on_scope_gap: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "min_support_supported": self.min_support_supported,
            "min_support_strong": self.min_support_strong,
            "verified_requires_authoritative": (
                self.verified_requires_authoritative),
            "verified_requires_independence": (
                self.verified_requires_independence),
            "verified_never_from_model_only": (
                self.verified_never_from_model_only),
            "stale_after_days": self.stale_after_days,
            "expire_evidence": self.expire_evidence,
            "value_tolerance": self.value_tolerance,
            "partial_on_scope_gap": self.partial_on_scope_gap,
            "rules_note": (
                "VERIFIED requires admissible original evidence, "
                "integrity valid, temporal relevance, authority, no "
                "unresolved contradictions — model-origin evidence "
                "can never corroborate into VERIFIED by itself"
            ),
        }


@dataclass(frozen=True)
class EvidencePolicy:
    """Security + bounding limits for evidence handling."""

    version: str = "1.0"
    max_payload_bytes: int = 262_144        # 256 KB per evidence payload
    max_evidence_per_claim: int = 500
    max_graph_depth: int = 6
    max_graph_nodes: int = 500
    max_report_chars: int = 64_000
    max_text_chars: int = 8_192

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "max_payload_bytes": self.max_payload_bytes,
            "max_evidence_per_claim": self.max_evidence_per_claim,
            "max_graph_depth": self.max_graph_depth,
            "max_graph_nodes": self.max_graph_nodes,
            "max_report_chars": self.max_report_chars,
            "max_text_chars": self.max_text_chars,
        }


class EvidencePolicyRegistry:
    """Register/retrieve versioned policies (defaults always present)."""

    def __init__(self) -> None:
        self._confidence: dict[str, ConfidencePolicy] = {}
        self._verification: dict[str, VerificationPolicy] = {}
        self._evidence: dict[str, EvidencePolicy] = {}
        self.register_confidence(ConfidencePolicy())
        self.register_verification(VerificationPolicy())
        self.register_evidence(EvidencePolicy())

    # -- registration ------------------------------------------------------
    def register_confidence(self, policy: ConfidencePolicy) -> None:
        self._confidence[policy.version] = policy

    def register_verification(self, policy: VerificationPolicy) -> None:
        self._verification[policy.version] = policy

    def register_evidence(self, policy: EvidencePolicy) -> None:
        self._evidence[policy.version] = policy

    # -- lookup ------------------------------------------------------------
    @staticmethod
    def _pick(store: Mapping[str, Any], version: str | None,
              kind: str) -> Any:
        if version is None:
            # deterministic "latest": highest semver-ish string
            if not store:
                raise PolicyNotFoundError(
                    f"no {kind} policies registered",
                    context={"kind": kind})
            return store[sorted(store)[-1]]
        if version not in store:
            raise PolicyNotFoundError(
                f"unknown {kind} policy version {version!r}",
                context={"kind": kind, "version": version,
                         "available": sorted(store)})
        return store[version]

    def confidence(self, version: str | None = None) -> ConfidencePolicy:
        return self._pick(self._confidence, version, "confidence")

    def verification(self, version: str | None = None) -> VerificationPolicy:
        return self._pick(self._verification, version, "verification")

    def evidence(self, version: str | None = None) -> EvidencePolicy:
        return self._pick(self._evidence, version, "evidence")

    def versions(self, kind: str) -> list[str]:
        table = {
            "confidence": self._confidence,
            "verification": self._verification,
            "evidence": self._evidence,
        }.get(kind)
        if table is None:
            raise PolicyNotFoundError(
                f"unknown policy kind {kind!r}",
                context={"kind": kind})
        return sorted(table)

    def snapshot(self) -> dict[str, Any]:
        """JSON-safe view of every registered policy."""
        return {
            "confidence": {v: p.as_dict()
                           for v, p in self._confidence.items()},
            "verification": {v: p.as_dict()
                             for v, p in self._verification.items()},
            "evidence": {v: p.as_dict()
                         for v, p in self._evidence.items()},
            "active": {
                "confidence": self.confidence().version,
                "verification": self.verification().version,
                "evidence": self.evidence().version,
            },
        }

    def persist_defaults(self, store: Any) -> list[str]:
        """Write every registered policy definition to the store."""
        ids: list[str] = []
        for v, p in self._confidence.items():
            ids.append(store.put_policy("confidence", v, p.as_dict()))
        for v, p in self._verification.items():
            ids.append(store.put_policy("verification", v, p.as_dict()))
        for v, p in self._evidence.items():
            ids.append(store.put_policy("evidence", v, p.as_dict()))
        return ids
