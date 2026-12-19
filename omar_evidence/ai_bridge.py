"""AI integration with strict evidence boundaries.

AI may extract *candidate* claims, suggest relationships and write
explanations — it may never invent evidence, change source records, or
mark a claim VERIFIED.  Every extraction carries full provenance
(model, prompt version, inputs, validation, review state) and enters
the deterministic verification pipeline like any other claim.

If no AI service is bound, everything here degrades gracefully: the
evidence infrastructure keeps working without it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Mapping

from .claims import ClaimRegistry
from .errors import EvidenceValidationError, VerificationError
from .models import VerificationAssessment, iso, now_utc
from .security import wrap_untrusted
from .types import ClaimCategory, DerivationMethod

__all__ = [
    "AiEvidenceBridge",
    "ExtractionResult",
    "EXTRACTION_SCHEMA",
]

_Emit = Callable[[str, Mapping[str, Any]], None] | None

#: Structured-output contract for claim extraction.  Anything that
#: does not validate is discarded with recorded errors — never
#: persisted as fact.
EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["claims"],
    "properties": {
        "claims": {
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "required": ["text", "category", "subject", "predicate"],
                "properties": {
                    "text": {"type": "string", "maxLength": 2000},
                    "category": {"type": "string", "enum": [
                        c.value for c in ClaimCategory]},
                    "subject": {"type": "string", "maxLength": 256},
                    "predicate": {"type": "string", "maxLength": 256},
                    "value": {"type": ["string", "null"]},
                    "units": {"type": ["string", "null"]},
                    "currency": {"type": ["string", "null"]},
                    "period_start": {"type": ["string", "null"]},
                    "period_end": {"type": ["string", "null"]},
                },
                "additionalProperties": False,
            },
        },
    },
    "additionalProperties": False,
}


@dataclass(frozen=True)
class ExtractionResult:
    """Outcome of one AI extraction attempt (always safe to inspect)."""

    ai_available: bool
    claims: tuple[Any, ...]
    provider_id: str = ""
    model_id: str = ""
    prompt_version: str = ""
    executed_at: datetime | None = None
    input_evidence_ids: tuple[str, ...] = ()
    validation: Mapping[str, Any] | None = None
    reason: str = ""
    raw_response_chars: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "ai_available": self.ai_available,
            "claim_ids": [c.claim_id for c in self.claims],
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "prompt_version": self.prompt_version,
            "executed_at": iso(self.executed_at),
            "input_evidence_ids": list(self.input_evidence_ids),
            "validation": dict(self.validation) if self.validation
            else None,
            "reason": self.reason,
            "raw_response_chars": self.raw_response_chars,
        }


def validate_extraction(payload: Any) -> tuple[list[dict[str, Any]],
                                               list[str]]:
    """Strict schema validation of an AI extraction payload.

    Returns ``(claim_specs, errors)`` — errors are never ignored and
    invalid specs are dropped, not partially applied.
    """
    errors: list[str] = []
    if not isinstance(payload, Mapping):
        return [], [f"payload must be an object, got "
                    f"{type(payload).__name__}"]
    raw_claims = payload.get("claims")
    if not isinstance(raw_claims, list):
        return [], ["payload.claims must be an array"]
    specs: list[dict[str, Any]] = []
    allowed = {c.value for c in ClaimCategory}
    for i, item in enumerate(raw_claims[:20]):
        if not isinstance(item, Mapping):
            errors.append(f"claims[{i}] must be an object")
            continue
        unknown = set(item) - set(
            EXTRACTION_SCHEMA["properties"]["claims"]["items"]["properties"])
        if unknown:
            errors.append(f"claims[{i}] unknown fields: {sorted(unknown)}")
            continue
        text = item.get("text")
        subject = item.get("subject")
        predicate = item.get("predicate")
        category = item.get("category")
        bad = False
        for name, val, max_len in (
            ("text", text, 2000), ("subject", subject, 256),
            ("predicate", predicate, 256),
        ):
            if not isinstance(val, str) or not val.strip() \
                    or len(val) > max_len:
                errors.append(f"claims[{i}].{name} invalid")
                bad = True
        if not isinstance(category, str) or category not in allowed:
            errors.append(f"claims[{i}].category invalid: "
                          f"{category!r}")
            bad = True
        if bad:
            continue
        spec = {
            "text": text.strip(),
            "category": category,
            "subject": subject.strip(),
            "predicate": predicate.strip(),
            "value": item.get("value"),
            "units": item.get("units"),
            "currency": item.get("currency"),
            "period_start": item.get("period_start"),
            "period_end": item.get("period_end"),
        }
        if spec["value"] is not None and not isinstance(spec["value"],
                                                        str):
            errors.append(f"claims[{i}].value must be a string or null")
            continue
        specs.append(spec)
    if len(raw_claims) > 20:
        errors.append("claims array exceeds 20 items (truncated)")
    return specs, errors


class AiEvidenceBridge:
    """Optional AI layer — extraction, explanation, questions."""

    def __init__(
        self,
        claims: ClaimRegistry,
        *,
        invoke: Callable[[str], str] | None = None,
        provider_id: str = "",
        model_id: str = "",
        prompt_version: str = "extract-v1",
        emit: _Emit = None,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._claims = claims
        self._invoke = invoke
        self._provider_id = provider_id
        self._model_id = model_id
        self._prompt_version = prompt_version
        self._emit = emit
        self._clock = clock

    @property
    def available(self) -> bool:
        return self._invoke is not None

    def bind(self, invoke: Callable[[str], str], *, provider_id: str = "",
             model_id: str = "", prompt_version: str | None = None
             ) -> None:
        self._invoke = invoke
        self._provider_id = provider_id
        self._model_id = model_id
        if prompt_version:
            self._prompt_version = prompt_version

    # -- extraction --------------------------------------------------------
    def build_prompt(self, evidence_texts: list[str]) -> str:
        """Instruction + untrusted-wrapped evidence (boundary marked)."""
        joined = "\n---\n".join(evidence_texts[:20])
        return (
            "Extract structured claim candidates from the evidence "
            "below. Return ONLY JSON matching this schema:\n"
            + json.dumps(EXTRACTION_SCHEMA, sort_keys=True)
            + "\nRules: use only information present in the evidence; "
              "never invent facts, numbers, sources or citations; "
              "value must be a decimal string or null; if the evidence "
              "is ambiguous, omit the claim.\n"
            + wrap_untrusted(joined)
        )

    def extract_claims(
        self,
        evidence_ids: list[str] | tuple[str, ...],
        *,
        evidence_texts: Mapping[str, str] | None = None,
        max_claims: int = 10,
    ) -> ExtractionResult:
        """Attempt AI extraction; never required for core operation."""
        executed = self._clock()
        inputs = tuple(evidence_ids)
        if self._invoke is None:
            return ExtractionResult(
                ai_available=False, claims=(),
                executed_at=executed, input_evidence_ids=inputs,
                reason="no AI service bound — deterministic "
                       "verification continues without AI",
            )
        texts = list((evidence_texts or {}).get(eid, eid)
                     for eid in inputs)
        prompt = self.build_prompt(texts)
        try:
            raw = self._invoke(prompt)
        except Exception as exc:  # noqa: BLE001 - AI failure isolation
            return ExtractionResult(
                ai_available=True, claims=(),
                provider_id=self._provider_id,
                model_id=self._model_id,
                prompt_version=self._prompt_version,
                executed_at=executed, input_evidence_ids=inputs,
                validation={"valid": False,
                            "errors": [f"invocation failed: {exc}"]},
                reason="AI invocation failed — no claims accepted",
            )
        if not isinstance(raw, str):
            raw = str(raw)
        payload = _parse_json_object(raw)
        if payload is None:
            return ExtractionResult(
                ai_available=True, claims=(),
                provider_id=self._provider_id,
                model_id=self._model_id,
                prompt_version=self._prompt_version,
                executed_at=executed, input_evidence_ids=inputs,
                validation={"valid": False,
                            "errors": ["response is not a JSON object"]},
                reason="unparseable AI response rejected",
                raw_response_chars=len(raw),
            )
        specs, errors = validate_extraction(payload)
        validation = {
            "valid": not errors,
            "errors": errors,
            "accepted": len(specs),
            "schema": "extraction-v1",
        }
        created: list[Any] = []
        for spec in specs[:max_claims]:
            extraction_meta = {
                "provider_id": self._provider_id,
                "model_id": self._model_id,
                "prompt_version": self._prompt_version,
                "executed_at": iso(executed),
                "input_evidence_ids": list(inputs),
                "validation": validation,
                "reviewed": False,
                "reviewed_by": None,
            }
            claim, was_created = self._claims.create(
                text=spec["text"],
                category=spec["category"],
                subject=spec["subject"],
                predicate=spec["predicate"],
                value=spec["value"],
                units=spec["units"],
                currency=spec["currency"],
                period_start=spec["period_start"],
                period_end=spec["period_end"],
                derivation_method=DerivationMethod.AI_EXTRACTION,
                extraction=extraction_meta,
            )
            if was_created:
                created.append(claim)
        return ExtractionResult(
            ai_available=True,
            claims=tuple(created),
            provider_id=self._provider_id,
            model_id=self._model_id,
            prompt_version=self._prompt_version,
            executed_at=executed,
            input_evidence_ids=inputs,
            validation=validation,
            reason=("all specs rejected" if errors and not specs
                    else f"{len(created)} claim candidate(s) stored "
                         "as ai_extraction — unreviewed"),
            raw_response_chars=len(raw),
        )

    # -- explanations ------------------------------------------------------
    def explain(
        self, assessment: VerificationAssessment, *, use_ai: bool = False
    ) -> dict[str, Any]:
        """Deterministic explanation by default; AI only on request.

        The explanation never changes the assessment — it narrates it.
        """
        report = assessment.report or {}
        deterministic = (
            f"Claim {assessment.claim_id} assessed "
            f"{assessment.status.value} as of "
            f"{iso(assessment.as_of)}. "
            f"{len(assessment.supporting_ids)} support(s), "
            f"{len(assessment.contradicting_ids)} contradiction(s), "
            f"{len(assessment.rules_applied)} rules applied."
        )
        out: dict[str, Any] = {
            "claim_id": assessment.claim_id,
            "assessment_id": assessment.assessment_id,
            "text": deterministic,
            "ai_generated": False,
            "status": assessment.status.value,
        }
        if use_ai and self._invoke is not None:
            prompt = (
                "Explain the following deterministic verification "
                "assessment in 3 sentences. Do not add facts, do not "
                "change the status, do not cite sources not present.\n"
                + wrap_untrusted(json.dumps(
                    {"status": assessment.status.value,
                     "rules": list(assessment.rules_applied),
                     "uncertainty": list(assessment.uncertainty),
                     "needed": list(assessment.needed),
                     "report_summary": {
                         "claim": report.get("claim"),
                         "confidence": report.get("confidence_overall"),
                     }},
                    sort_keys=True, default=str))
            )
            try:
                text = self._invoke(prompt)
                if isinstance(text, str) and text.strip():
                    out["text"] = text.strip()[:4000]
                    out["ai_generated"] = True
                    out["provider_id"] = self._provider_id
                    out["model_id"] = self._model_id
            except Exception as exc:  # noqa: BLE001 - AI optional
                out["ai_error"] = str(exc)[:200]
        return out

    def questions_for(self, assessment: VerificationAssessment
                      ) -> list[str]:
        """Verification questions derived from gaps (deterministic)."""
        qs: list[str] = []
        for need in assessment.needed:
            qs.append(f"What evidence would satisfy: {need}?")
        for unc in assessment.uncertainty[:5]:
            qs.append(f"How could we resolve: {unc}?")
        if assessment.status.value == "disputed":
            qs.append(
                "Which source's methodology explains the open conflict?")
        return qs[:10]


def _parse_json_object(raw: str) -> Mapping[str, Any] | None:
    """Tolerate code fences; reject everything else."""
    text = raw.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    if fence:
        text = fence.group(1).strip()
    if not text.startswith("{"):
        # try to locate the first object
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            return None
        text = text[start:end + 1]
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, Mapping):
        return None
    return payload
