"""Machine- and human-readable verification reports.

Reports are built from persisted assessments only — they can never
display fabricated sources or unsupported certainty, because every
section is derived from stored evidence/claim/conflict rows.
"""

from __future__ import annotations

from typing import Any, Mapping

from .models import VerificationAssessment, iso
from .verification import build_report, build_summary

__all__ = ["VerificationReport", "report_from_assessment"]


class VerificationReport:
    """Read-only view over one persisted assessment's report dict."""

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._data = dict(data)

    @classmethod
    def from_assessment(cls, assessment: VerificationAssessment
                        ) -> "VerificationReport":
        if assessment.report:
            return cls(assessment.report)
        raise ValueError(
            "assessment has no stored report payload "
            f"({assessment.assessment_id})")

    # -- the 16 required sections ----------------------------------------
    @property
    def claim(self) -> dict[str, Any]:
        return dict(self._data.get("claim") or {})

    @property
    def status(self) -> str:
        return str(self._data.get("verification_status", "unknown"))

    @property
    def assessment_timestamp(self) -> str | None:
        return self._data.get("assessment_timestamp")

    @property
    def as_of(self) -> str | None:
        return self._data.get("as_of")

    @property
    def applicable_period(self) -> str:
        return str(self._data.get("applicable_period", ""))

    @property
    def supporting_evidence(self) -> list[dict[str, Any]]:
        return list(self._data.get("supporting_evidence") or [])

    @property
    def contradicting_evidence(self) -> list[dict[str, Any]]:
        return list(self._data.get("contradicting_evidence") or [])

    @property
    def source_identities(self) -> list[dict[str, Any]]:
        return list(self._data.get("source_identities") or [])

    @property
    def source_independence(self) -> dict[str, Any]:
        return dict(self._data.get("source_independence") or {})

    @property
    def evidence_freshness(self) -> Any:
        return self._data.get("evidence_freshness")

    @property
    def conflicts(self) -> list[dict[str, Any]]:
        return list(self._data.get("conflicts") or [])

    @property
    def confidence_dimensions(self) -> dict[str, Any]:
        return dict(self._data.get("confidence_dimensions") or {})

    @property
    def rules_applied(self) -> list[str]:
        return list(self._data.get("verification_rules_applied") or [])

    @property
    def excluded_evidence(self) -> list[dict[str, Any]]:
        return list(self._data.get("excluded_evidence") or [])

    @property
    def remaining_uncertainty(self) -> list[str]:
        return list(self._data.get("remaining_uncertainty") or [])

    @property
    def additional_evidence_needed(self) -> list[str]:
        return list(self._data.get("additional_evidence_needed") or [])

    @property
    def traceability(self) -> dict[str, Any]:
        return dict(self._data.get("traceability") or {})

    @property
    def confidence_overall(self) -> float | None:
        return self._data.get("confidence_overall")

    def as_dict(self) -> dict[str, Any]:
        """Full JSON-serializable report."""
        return dict(self._data)

    def summary(self) -> str:
        """Concise deterministic natural-language summary."""
        return build_summary(self._data)

    def section_names(self) -> list[str]:
        return [
            "claim", "verification_status", "assessment_timestamp",
            "as_of", "applicable_period", "supporting_evidence",
            "contradicting_evidence", "source_identities",
            "source_independence", "evidence_freshness", "conflicts",
            "confidence_dimensions", "verification_rules_applied",
            "excluded_evidence", "remaining_uncertainty",
            "additional_evidence_needed", "traceability",
        ]

    def missing_sections(self) -> list[str]:
        return [s for s in self.section_names() if s not in self._data]


def report_from_assessment(
    assessment: VerificationAssessment
) -> VerificationReport:
    return VerificationReport.from_assessment(assessment)


__all__.append("build_report")  # re-export for module-level use
