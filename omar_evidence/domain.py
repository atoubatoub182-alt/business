"""Financial-domain validators — extensible, not one giant conditional.

Each validator knows how to (a) sanity-check evidence of its domain
and (b) decide whether two observations are *comparable* before any
contradiction is declared.  Apparent disagreements caused by currency,
units, period, adjustment or accounting-basis differences are
explained, not conflicts.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from .models import ClaimRecord, EvidenceRecord
from .types import (
    ClaimCategory,
    ConflictCategory,
    ConflictComparability,
    EvidenceType,
)

__all__ = [
    "ComparabilityResult",
    "DomainValidator",
    "DomainValidatorRegistry",
    "MarketDataValidator",
    "FundamentalsValidator",
    "MacroValidator",
    "DisclosureValidator",
    "NewsValidator",
    "ShariahValidator",
    "default_validators",
]


class ComparabilityResult:
    """Whether two observations (or claim vs evidence) may be compared."""

    __slots__ = ("state", "factors", "reasons")

    def __init__(
        self,
        state: ConflictComparability,
        factors: dict[str, Any] | None = None,
        reasons: list[str] | None = None,
    ) -> None:
        self.state = state
        self.factors = dict(factors or {})
        self.reasons = list(reasons or [])

    @property
    def comparable(self) -> bool:
        return self.state is ConflictComparability.COMPARABLE

    @classmethod
    def yes(cls, **factors: Any) -> "ComparabilityResult":
        return cls(ConflictComparability.COMPARABLE, factors=factors)

    @classmethod
    def no(cls, reason: str, **factors: Any) -> "ComparabilityResult":
        return cls(ConflictComparability.NOT_COMPARABLE,
                   factors=factors, reasons=[reason])

    @classmethod
    def unknown(cls, reason: str, **factors: Any) -> "ComparabilityResult":
        return cls(ConflictComparability.UNKNOWN,
                   factors=factors, reasons=[reason])

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "factors": self.factors,
            "reasons": self.reasons,
        }


def _dec(value: Any) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _payload(ev: EvidenceRecord) -> Mapping[str, Any]:
    return ev.payload


class DomainValidator(ABC):
    """Base contract for per-domain validation + comparability."""

    name: str = "base"
    evidence_types: tuple[EvidenceType, ...] = ()
    claim_categories: tuple[ClaimCategory, ...] = ()

    def applies_to_evidence(self, ev: EvidenceRecord) -> bool:
        return ev.evidence_type in self.evidence_types

    def applies_to_claim(self, claim: ClaimRecord) -> bool:
        return claim.category in self.claim_categories

    @abstractmethod
    def validate(self, ev: EvidenceRecord) -> list[dict[str, Any]]:
        """Return issue dicts ``{code, message, severity}``."""

    @abstractmethod
    def comparability(self, a: EvidenceRecord,
                      b: EvidenceRecord) -> ComparabilityResult:
        """Compare two observations of this domain."""

    # -- shared helpers ----------------------------------------------------
    @staticmethod
    def _issue(code: str, message: str,
               severity: str = "warning") -> dict[str, Any]:
        return {"code": code, "message": message, "severity": severity}

    @staticmethod
    def _first(payload: Mapping[str, Any], *keys: str) -> Any:
        for k in keys:
            if k in payload and payload[k] is not None:
                return payload[k]
        return None

    def _base_comparability(
        self, a: EvidenceRecord, b: EvidenceRecord,
        *, identity_keys: tuple[str, ...],
        unit_keys: tuple[str, ...] = ("currency", "units"),
    ) -> ComparabilityResult:
        """Shared comparability: identity fields + currency/units."""
        pa, pb = _payload(a), _payload(b)
        factors: dict[str, Any] = {}
        # instrument / subject identity
        if a.instrument_id and b.instrument_id \
                and a.instrument_id != b.instrument_id:
            return ComparabilityResult.no(
                "different instruments",
                instrument=[a.instrument_id, b.instrument_id])
        factors["instrument"] = a.instrument_id or b.instrument_id
        for key in identity_keys:
            va, vb = self._first(pa, key), self._first(pb, key)
            if va is not None and vb is not None and str(va) != str(vb):
                return ComparabilityResult.no(
                    f"different {key}: {va!r} vs {vb!r}",
                    **{key: [va, vb]})
            factors[key] = va if va is not None else vb
        # currency / units must match when both present
        for key in unit_keys:
            va = a.currency if key == "currency" else self._first(pa, key)
            vb = b.currency if key == "currency" else self._first(pb, key)
            if key == "currency":
                va, vb = a.currency, b.currency
            if va and vb and va != vb:
                return ComparabilityResult.no(
                    f"different {key}: {va} vs {vb}",
                    **{key: [va, vb]})
            factors[key] = va or vb
        # adjusted vs unadjusted
        adj_a = bool(pa.get("adjusted", False))
        adj_b = bool(pb.get("adjusted", False))
        if adj_a != adj_b:
            return ComparabilityResult.no(
                "adjusted vs unadjusted observations",
                adjusted=[adj_a, adj_b])
        factors["adjusted"] = adj_a
        # identical observation slot? (same fingerprint → duplicates)
        if a.fingerprint == b.fingerprint:
            return ComparabilityResult.yes(
                **factors, duplicate=True)
        return ComparabilityResult.yes(**factors)


class MarketDataValidator(DomainValidator):
    name = "market_data"
    evidence_types = (EvidenceType.MARKET_OBSERVATION,)
    claim_categories = (ClaimCategory.MARKET_DATA,)

    REQUIRED_PAYLOAD = ("ts",)
    VALUE_KEYS = ("close", "price", "value", "open", "high", "low")

    def validate(self, ev: EvidenceRecord) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        p = _payload(ev)
        for key in self.REQUIRED_PAYLOAD:
            if key not in p:
                issues.append(self._issue(
                    "missing_field", f"payload missing {key!r}", "error"))
        if not ev.instrument_id:
            issues.append(self._issue(
                "missing_instrument",
                "market observation without instrument identity", "error"))
        if not ev.currency:
            issues.append(self._issue(
                "missing_currency", "no currency on market observation",
                "warning"))
        latency = p.get("latency")
        if latency not in (None, "real_time", "delayed", "eod", "eod_delayed",
                           "end_of_day"):
            issues.append(self._issue(
                "bad_latency_label",
                f"unknown latency label {latency!r}", "warning"))
        if p.get("adjusted") is not None and not isinstance(
                p.get("adjusted"), bool):
            issues.append(self._issue(
                "bad_adjusted_flag", "adjusted flag must be boolean",
                "error"))
        return issues

    def comparability(self, a: EvidenceRecord,
                      b: EvidenceRecord) -> ComparabilityResult:
        base = self._base_comparability(
            a, b, identity_keys=("interval", "metric"))
        if not base.comparable:
            return base
        pa, pb = _payload(a), _payload(b)
        # observation timestamp must match (same slot)
        ta, tb = pa.get("ts"), pb.get("ts")
        if ta is not None and tb is not None and str(ta) != str(tb):
            return ComparabilityResult.no(
                f"different observation timestamps: {ta} vs {tb}",
                ts=[ta, tb], **base.factors)
        if a.reporting_period and b.reporting_period \
                and a.reporting_period != b.reporting_period:
            return ComparabilityResult.no(
                "different reporting periods",
                period=[a.reporting_period, b.reporting_period],
                **base.factors)
        return base


class FundamentalsValidator(DomainValidator):
    name = "fundamentals"
    evidence_types = (EvidenceType.FINANCIAL_STATEMENT,
                      EvidenceType.COMPANY_DISCLOSURE)
    claim_categories = (ClaimCategory.FUNDAMENTAL,)

    def validate(self, ev: EvidenceRecord) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        p = _payload(ev)
        if not ev.reporting_period and not p.get("period"):
            issues.append(self._issue(
                "missing_period",
                "fundamental fact without reporting period", "error"))
        if not ev.currency:
            issues.append(self._issue(
                "missing_currency", "fundamental without currency",
                "error"))
        dec = _dec(self._first(p, "value", "amount"))
        if dec is None:
            issues.append(self._issue(
                "missing_value", "no decimal value in payload", "error"))
        elif dec == 0 and p.get("explicit_zero") is not True:
            # zero must be explicitly asserted — missing never becomes 0
            issues.append(self._issue(
                "zero_without_basis",
                "value 0 without explicit_zero flag — missing must "
                "not masquerade as zero", "error"))
        return issues

    def comparability(self, a: EvidenceRecord,
                      b: EvidenceRecord) -> ComparabilityResult:
        base = self._base_comparability(
            a, b, identity_keys=("metric",))
        if not base.comparable:
            return base
        pa, pb = _payload(a), _payload(b)
        per_a = a.reporting_period or pa.get("period")
        per_b = b.reporting_period or pb.get("period")
        if per_a and per_b and str(per_a) != str(per_b):
            return ComparabilityResult.no(
                f"different reporting periods: {per_a} vs {per_b}",
                period=[per_a, per_b], **base.factors)
        basis_a, basis_b = pa.get("accounting_basis"), pb.get("accounting_basis")
        if basis_a and basis_b and basis_a != basis_b:
            return ComparabilityResult.no(
                f"different accounting basis: {basis_a} vs {basis_b}",
                accounting_basis=[basis_a, basis_b], **base.factors)
        if (basis_a is None) != (basis_b is None):
            return ComparabilityResult.unknown(
                "accounting basis unknown on one side — comparability "
                "not established",
                accounting_basis=[basis_a, basis_b], **base.factors)
        return base


class MacroValidator(DomainValidator):
    name = "macro"
    evidence_types = (EvidenceType.ECONOMIC_INDICATOR,
                      EvidenceType.CENTRAL_BANK_PUBLICATION)
    claim_categories = (ClaimCategory.ECONOMIC,)

    def validate(self, ev: EvidenceRecord) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        p = _payload(ev)
        if not self._first(p, "indicator", "indicator_id", "series"):
            issues.append(self._issue(
                "missing_indicator", "no indicator identity", "error"))
        if not self._first(p, "region", "geo", "country"):
            issues.append(self._issue(
                "missing_region", "no geographic region", "error"))
        if not self._first(p, "period", "observation_period") \
                and not ev.reporting_period:
            issues.append(self._issue(
                "missing_period", "no observation period", "error"))
        if self._first(p, "value") is None and "value" in p:
            issues.append(self._issue(
                "null_value", "null observation (missing ≠ zero)",
                "warning"))
        return issues

    def comparability(self, a: EvidenceRecord,
                      b: EvidenceRecord) -> ComparabilityResult:
        base = self._base_comparability(
            a, b,
            identity_keys=("indicator", "indicator_id", "region", "geo",
                           "seasonal_adjustment", "scale"))
        if not base.comparable:
            return base
        pa, pb = _payload(a), _payload(b)
        per_a = self._first(pa, "period", "observation_period") \
            or a.reporting_period
        per_b = self._first(pb, "period", "observation_period") \
            or b.reporting_period
        if per_a and per_b and str(per_a) != str(per_b):
            return ComparabilityResult.no(
                f"different observation periods: {per_a} vs {per_b}",
                period=[per_a, per_b], **base.factors)
        return base


class DisclosureValidator(DomainValidator):
    name = "disclosure"
    evidence_types = (EvidenceType.REGULATORY_FILING,
                      EvidenceType.OFFICIAL_ANNOUNCEMENT)
    claim_categories = (ClaimCategory.DISCLOSURE,)

    def validate(self, ev: EvidenceRecord) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        p = _payload(ev)
        if not self._first(p, "filing_id", "accession", "announcement_id"):
            issues.append(self._issue(
                "missing_filing_id", "no filing/announcement identity",
                "error"))
        if not self._first(p, "issuer", "issuer_id", "entity"):
            issues.append(self._issue(
                "missing_issuer", "no issuer identity", "error"))
        if p.get("amended") is True and not self._first(
                p, "original_filing_id", "amends"):
            issues.append(self._issue(
                "amended_without_original",
                "amended filing without original reference", "warning"))
        return issues

    def comparability(self, a: EvidenceRecord,
                      b: EvidenceRecord) -> ComparabilityResult:
        base = self._base_comparability(
            a, b, identity_keys=("issuer", "filing_type"))
        if not base.comparable:
            return base
        pa, pb = _payload(a), _payload(b)
        fa, fb = self._first(pa, "filing_id", "accession"), \
            self._first(pb, "filing_id", "accession")
        if fa and fb and fa == fb:
            return ComparabilityResult.yes(**base.factors, same_filing=True)
        # different filings can still be compared for statements if the
        # reporting period matches (checked by fundamentals-style keys)
        per_a = pa.get("period") or a.reporting_period
        per_b = pb.get("period") or b.reporting_period
        if per_a and per_b and str(per_a) != str(per_b):
            return ComparabilityResult.no(
                "different filing reporting periods",
                period=[per_a, per_b], **base.factors)
        return base


class NewsValidator(DomainValidator):
    name = "news"
    evidence_types = (EvidenceType.NEWS_METADATA,)
    claim_categories = (ClaimCategory.NEWS,)

    def validate(self, ev: EvidenceRecord) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        p = _payload(ev)
        if not self._first(p, "headline", "title"):
            issues.append(self._issue(
                "missing_headline", "news metadata without headline",
                "error"))
        if ev.published_at is None:
            issues.append(self._issue(
                "missing_published_at",
                "news without publication timestamp", "error"))
        if p.get("full_text"):
            issues.append(self._issue(
                "full_text_present",
                "full article text must not be stored (copyright) — "
                "metadata/links/excerpts only", "error"))
        return issues

    def comparability(self, a: EvidenceRecord,
                      b: EvidenceRecord) -> ComparabilityResult:
        base = self._base_comparability(a, b, identity_keys=())
        if not base.comparable:
            return base
        pa, pb = _payload(a), _payload(b)
        ua, ub = self._first(pa, "canonical_url", "url"), \
            self._first(pb, "canonical_url", "url")
        if ua and ub and ua == ub:
            return ComparabilityResult.yes(**base.factors,
                                           duplicate_url=True)
        ha = str(self._first(pa, "headline", "title") or "").strip().lower()
        hb = str(self._first(pb, "headline", "title") or "").strip().lower()
        if ha and hb and ha == hb:
            return ComparabilityResult.yes(**base.factors,
                                           duplicate_headline=True)
        return base


class ShariahValidator(DomainValidator):
    """Screening calculations are calculations — never rulings."""

    name = "shariah"
    evidence_types = (EvidenceType.DERIVED_CALCULATION,
                      EvidenceType.RESEARCH_REPORT)
    claim_categories = (ClaimCategory.SHARIAH,)

    def validate(self, ev: EvidenceRecord) -> list[dict[str, Any]]:
        issues: list[dict[str, Any]] = []
        p = _payload(ev)
        is_screening = bool(p.get("screening") or p.get("is_screening_calculation"))
        if is_screening:
            if not self._first(p, "methodology", "screening_methodology"):
                issues.append(self._issue(
                    "missing_methodology",
                    "screening result without methodology reference",
                    "error"))
            if not self._first(p, "methodology_version",
                               "screening_version"):
                issues.append(self._issue(
                    "missing_methodology_version",
                    "screening result without methodology version",
                    "error"))
            if not p.get("basis"):
                issues.append(self._issue(
                    "missing_basis",
                    "screening result must state its financial basis",
                    "warning"))
        # underlying financial figures must remain raw facts
        for key in ("revenue", "net_income", "debt"):
            if key in p and p[key] is None:
                issues.append(self._issue(
                    "null_financial",
                    f"{key} is null — never substitute zero", "warning"))
        return issues

    def comparability(self, a: EvidenceRecord,
                      b: EvidenceRecord) -> ComparabilityResult:
        base = self._base_comparability(
            a, b, identity_keys=("metric",))
        if not base.comparable:
            return base
        pa, pb = _payload(a), _payload(b)
        ma = self._first(pa, "methodology", "screening_methodology")
        mb = self._first(pb, "methodology", "screening_methodology")
        if ma and mb and ma != mb:
            return ComparabilityResult.no(
                f"different screening methodologies: {ma} vs {mb}",
                methodology=[ma, mb], **base.factors)
        va = self._first(pa, "methodology_version", "screening_version")
        vb = self._first(pb, "methodology_version", "screening_version")
        if va and vb and va != vb:
            return ComparabilityResult.no(
                f"different methodology versions: {va} vs {vb}",
                methodology_version=[va, vb], **base.factors)
        return base


class DomainValidatorRegistry:
    """Ordered validator set — new domains register here."""

    def __init__(self) -> None:
        self._validators: list[DomainValidator] = []

    def register(self, validator: DomainValidator) -> None:
        if any(v.name == validator.name for v in self._validators):
            raise ValueError(
                f"duplicate domain validator {validator.name!r}")
        self._validators.append(validator)

    @property
    def validators(self) -> tuple[DomainValidator, ...]:
        return tuple(self._validators)

    def for_evidence(self, ev: EvidenceRecord) -> DomainValidator | None:
        for v in self._validators:
            if v.applies_to_evidence(ev):
                return v
        return None

    def for_claim(self, claim: ClaimRecord) -> DomainValidator | None:
        for v in self._validators:
            if v.applies_to_claim(claim):
                return v
        return None

    def validate(self, ev: EvidenceRecord) -> list[dict[str, Any]]:
        v = self.for_evidence(ev)
        return v.validate(ev) if v else []

    def comparability(self, a: EvidenceRecord,
                      b: EvidenceRecord) -> ComparabilityResult:
        v = self.for_evidence(a) or self.for_evidence(b)
        if v is None:
            # no domain knowledge → comparability unknown, never assumed
            return ComparabilityResult.unknown(
                "no domain validator for this evidence type")
        if a.evidence_type != b.evidence_type:
            return ComparabilityResult.no(
                "different evidence types",
                evidence_type=[a.evidence_type.value,
                               b.evidence_type.value])
        return v.comparability(a, b)


def default_validators() -> DomainValidatorRegistry:
    reg = DomainValidatorRegistry()
    for v in (MarketDataValidator(), FundamentalsValidator(),
              MacroValidator(), DisclosureValidator(), NewsValidator(),
              ShariahValidator()):
        reg.register(v)
    return reg
