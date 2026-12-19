"""Explainable, dimension-based confidence assessment.

Nine named dimensions stay visible — the overall value is a weighted
mean over *assessed* dimensions only (per versioned policy).  Missing
data yields ``None``, never a silent zero or a perfect score.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Mapping

from .policy import ConfidencePolicy, EvidencePolicyRegistry
from .models import now_utc

__all__ = ["ConfidenceAssessment", "ConfidenceAssessmentService"]

DIMENSIONS: tuple[str, ...] = (
    "source_reliability",
    "evidence_integrity",
    "directness",
    "freshness",
    "claim_support",
    "independent_corroboration",
    "contradiction_severity",
    "temporal_relevance",
    "overall",
)


@dataclass(frozen=True)
class ConfidenceAssessment:
    """Per-dimension confidence with visible bases and assumptions."""

    dimensions: Mapping[str, Any]
    overall: float | None
    policy_version: str
    assumptions: tuple[str, ...] = ()
    computed_at: datetime | None = None

    def value(self, name: str) -> float | None:
        entry = self.dimensions.get(name)
        if entry is None:
            return None
        if isinstance(entry, Mapping):
            return entry.get("value")
        return entry

    def as_dict(self) -> dict[str, Any]:
        return {
            "overall": self.overall,
            "policy_version": self.policy_version,
            "dimensions": {
                k: (dict(v) if isinstance(v, Mapping) else v)
                for k, v in self.dimensions.items()
            },
            "assumptions": list(self.assumptions),
            "computed_at": (self.computed_at.isoformat()
                            if self.computed_at else None),
        }


class ConfidenceAssessmentService:
    """Builds a :class:`ConfidenceAssessment` from verifier context."""

    def __init__(
        self,
        policies: EvidencePolicyRegistry | None = None,
        *,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._policies = policies or EvidencePolicyRegistry()
        self._clock = clock

    @property
    def policy(self) -> ConfidencePolicy:
        return self._policies.confidence()

    def assess(self, context: Mapping[str, Any],
               *, policy_version: str | None = None
               ) -> ConfidenceAssessment:
        """Compute dimensions from an explicit verifier context.

        Expected context keys (all optional, ``None`` = unknown):

        ``source_reliability_values`` list[float|None],
        ``integrity_fraction`` float|None,
        ``directness_fraction`` float|None,
        ``newest_support_age_days`` float|None, ``stale`` bool,
        ``support_count`` int, ``contradiction_count`` int,
        ``corroboration`` int|None, ``independence_value`` float|None,
        ``conflict_severities`` list[str], ``unresolved_conflicts`` int,
        ``temporal_match_fraction`` float|None,
        ``scope_gaps`` list[str], ``model_only`` bool,
        ``authority`` bool.
        """
        policy = self._policies.confidence(
            policy_version or self._policies.confidence().version)
        dims: dict[str, Any] = {}
        assumptions: list[str] = []

        # 1) source reliability — mean of known values; unknown excluded
        rel_values = [v for v in context.get(
            "source_reliability_values") or () if v is not None]
        if rel_values:
            dims["source_reliability"] = _dim(
                round(sum(rel_values) / len(rel_values), 2),
                basis=f"mean of {len(rel_values)} assessed source "
                      f"reliability value(s)",
                excluded=len(context.get(
                    "source_reliability_values") or ()) - len(rel_values))
        else:
            dims["source_reliability"] = _dim(
                None, basis="no assessed source reliability data")
            assumptions.append(
                "source reliability unknown — not imputed (None)")

        # 2) evidence integrity
        frac = context.get("integrity_fraction")
        dims["evidence_integrity"] = _dim(
            None if frac is None else round(float(frac), 2),
            basis="share of considered evidence with valid content "
                  "hashes")

        # 3) directness
        direct = context.get("directness_fraction")
        dims["directness"] = _dim(
            None if direct is None else round(float(direct), 2),
            basis="share of supports from primary/direct sources")

        # 4) freshness
        age = context.get("newest_support_age_days")
        if age is None:
            dims["freshness"] = _dim(None,
                                     basis="no dated supporting evidence")
        else:
            stale_after = 30
            if age <= stale_after:
                val = 1.0
            elif age <= stale_after * 3:
                val = 0.5
            else:
                val = 0.1
            dims["freshness"] = _dim(
                round(val, 2),
                basis=f"newest support is {round(age, 1)} days old "
                      f"(stale_after={stale_after}d)")
            if context.get("stale"):
                assumptions.append("supporting evidence is stale")

        # 5) claim support
        supports = int(context.get("support_count") or 0)
        if supports >= 2:
            sv = 1.0
        elif supports == 1:
            sv = 0.5
        else:
            sv = 0.0
        dims["claim_support"] = _dim(
            sv, basis=f"{supports} admissible supporting evidence")

        # 6) independent corroboration
        ind_val = context.get("independence_value")
        if ind_val is None:
            corroboration = context.get("corroboration")
            if corroboration is None or corroboration <= 1:
                dims["independent_corroboration"] = _dim(
                    None, basis="independence not established between "
                                "supporting sources")
                assumptions.append(
                    "unknown source independence is not counted as "
                    "independence")
            else:
                dims["independent_corroboration"] = _dim(
                    None, basis="corroboration reported without "
                                "pairwise independence data")
        else:
            dims["independent_corroboration"] = _dim(
                round(min(1.0, float(ind_val)), 2),
                basis=context.get("independence_note")
                or "established independent pairs / total pairs")
            if float(ind_val) <= 0.0:
                assumptions.append(
                    "supporting sources share upstream origins — "
                    "copies are not counted as independent "
                    "confirmation")

        # 7) contradiction severity
        unresolved = int(context.get("unresolved_conflicts") or 0)
        severities = list(context.get("conflict_severities") or ())
        if unresolved == 0 and not severities:
            cv = 1.0
            basis = "no contradictions detected"
        elif unresolved == 0:
            cv = 0.8
            basis = "contradictions exist but all are explained/resolved"
        else:
            if any(s in ("high", "critical") for s in severities):
                cv = 0.0
            elif "medium" in severities:
                cv = 0.25
            else:
                cv = 0.4
            basis = f"{unresolved} unresolved conflict(s); severities "\
                    f"{sorted(set(severities))}"
        dims["contradiction_severity"] = _dim(round(cv, 2), basis=basis)

        # 8) temporal relevance
        tm = context.get("temporal_match_fraction")
        dims["temporal_relevance"] = _dim(
            None if tm is None else round(float(tm), 2),
            basis="share of supports matching the claim's period")

        overall = policy.overall(
            {k: (v.get("value") if isinstance(v, Mapping) else v)
             for k, v in dims.items()})
        if overall is None:
            assumptions.append(
                f"overall withheld: fewer than {policy.min_dimensions} "
                "dimensions assessed")

        if context.get("model_only"):
            assumptions.append(
                "supports are model-origin only — capped below "
                "verified by rule")
        if context.get("scope_gaps"):
            assumptions.extend(
                f"scope gap: {g}" for g in context["scope_gaps"])

        return ConfidenceAssessment(
            dimensions=dims,
            overall=overall,
            policy_version=policy.version,
            assumptions=tuple(assumptions),
            computed_at=self._clock(),
        )


def _dim(value: float | None, *, basis: str,
         excluded: int = 0) -> dict[str, Any]:
    return {
        "value": value,
        "basis": basis,
        "excluded_evidence": excluded,
    }
