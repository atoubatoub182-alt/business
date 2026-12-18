"""Structured intelligence output: schema validation + typed envelopes.

* :func:`validate_json_schema` — dependency-free validator for the
  practical JSON Schema subset (type/properties/required/items/enum/
  const/pattern/length/number bounds/additionalProperties).
* :class:`OutputParser` — parses model text into :class:`StructuredResult`
  with **invalid-output recovery** (JSON extraction → single repair
  request → typed failure), confidence/evidence/warnings/missing/
  uncertainty extraction, and *explicit* uncertainty when the model
  provided none.

Confidence is metadata, never proof: ``StructuredResult`` documents
that a high confidence value does not imply factual correctness.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping

from .errors import SchemaValidationError, StructuredOutputError
from .types import StructuredResult

_JSON_OBJ_RE = re.compile(r"\{.*\}", re.DOTALL)

#: Envelope fields the parser lifts out of model output when present.
ENVELOPE_FIELDS = (
    "confidence",
    "evidence",
    "warnings",
    "missing",
    "uncertainty",
)


def validate_json_schema(
    data: Any, schema: Mapping[str, Any], *, path: str = "$"
) -> list[str]:
    """Validate ``data`` against a JSON-Schema subset.

    Returns a list of human-readable errors (empty = valid). Supported
    keywords: ``type``, ``properties``, ``required``, ``items``,
    ``additionalProperties``, ``enum``, ``const``, ``pattern``,
    ``minLength``, ``maxLength``, ``minimum``, ``maximum``,
    ``minItems``, ``maxItems``, ``oneOf`` (shallow).
    """
    errors: list[str] = []
    if not isinstance(schema, Mapping):
        return [f"{path}: schema must be an object"]

    if "const" in schema and data != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}")
    if "enum" in schema and data not in schema["enum"]:
        errors.append(
            f"{path}: value {data!r} not in enum "
            f"{list(schema['enum'])!r}"
        )

    expected_type = schema.get("type")
    if expected_type is not None:
        if not _type_matches(data, expected_type):
            errors.append(
                f"{path}: expected type {expected_type!r}, "
                f"got {type(data).__name__}"
            )
            return errors  # further checks would be noise

    if isinstance(data, str):
        if "minLength" in schema and len(data) < int(schema["minLength"]):
            errors.append(
                f"{path}: string shorter than {schema['minLength']}"
            )
        if "maxLength" in schema and len(data) > int(schema["maxLength"]):
            errors.append(
                f"{path}: string longer than {schema['maxLength']}"
            )
        if "pattern" in schema:
            try:
                if not re.search(str(schema["pattern"]), data):
                    errors.append(
                        f"{path}: string does not match pattern "
                        f"{schema['pattern']!r}"
                    )
            except re.error as exc:
                errors.append(f"{path}: invalid pattern in schema: {exc}")

    if isinstance(data, (int, float)) and not isinstance(data, bool):
        if "minimum" in schema and data < schema["minimum"]:
            errors.append(f"{path}: {data} < minimum {schema['minimum']}")
        if "maximum" in schema and data > schema["maximum"]:
            errors.append(f"{path}: {data} > maximum {schema['maximum']}")

    if isinstance(data, list):
        if "minItems" in schema and len(data) < int(schema["minItems"]):
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(data) > int(schema["maxItems"]):
            errors.append(f"{path}: more than {schema['maxItems']} items")
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping):
            for i, item in enumerate(data):
                errors.extend(
                    validate_json_schema(
                        item, item_schema, path=f"{path}[{i}]"
                    )
                )

    if isinstance(data, Mapping):
        props = schema.get("properties")
        if isinstance(props, Mapping):
            for name in schema.get("required", []) or []:
                if name not in data:
                    errors.append(f"{path}: missing required property {name!r}")
            additional = schema.get("additionalProperties", True)
            for key, value in data.items():
                if key in props:
                    errors.extend(
                        validate_json_schema(
                            value, props[key], path=f"{path}.{key}"
                        )
                    )
                elif additional is False:
                    errors.append(
                        f"{path}: unexpected property {key!r}"
                    )
                elif isinstance(additional, Mapping):
                    errors.extend(
                        validate_json_schema(
                            value, additional, path=f"{path}.{key}"
                        )
                    )

    one_of = schema.get("oneOf")
    if isinstance(one_of, list) and one_of:
        branch_errors = [
            validate_json_schema(data, branch, path=path)
            for branch in one_of
            if isinstance(branch, Mapping)
        ]
        if branch_errors and all(errs for errs in branch_errors):
            errors.append(f"{path}: value matches no oneOf branch")

    return errors


def _type_matches(data: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(data, Mapping)
    if expected == "array":
        return isinstance(data, list)
    if expected == "string":
        return isinstance(data, str)
    if expected == "integer":
        return isinstance(data, int) and not isinstance(data, bool)
    if expected == "number":
        return isinstance(data, (int, float)) and not isinstance(data, bool)
    if expected == "boolean":
        return isinstance(data, bool)
    if expected == "null":
        return data is None
    return True  # unknown type keyword: do not reject


def extract_json(text: str) -> Any | None:
    """Best-effort JSON extraction from model text (fenced or raw)."""
    text = text.strip()
    # ```json ... ``` fences
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        try:
            return json.loads(fence.group(1).strip())
        except json.JSONDecodeError:
            pass
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    match = _JSON_OBJ_RE.search(text)
    if match:
        candidate = match.group(0)
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            # Attempt progressive trimming of trailing garbage.
            for end in range(len(candidate), 1, -1):
                if candidate[end - 1] not in "}]":
                    continue
                try:
                    return json.loads(candidate[:end])
                except json.JSONDecodeError:
                    continue
    return None


class OutputParser:
    """Parse + validate + recover structured model output.

    ``repair_fn`` — optional callback ``(raw_text, errors) -> str`` that
    performs ONE repair request (the service wires it to the model with
    a repair instruction; cost of the repair is tracked by the caller).
    """

    def __init__(self, *, repair_fn: Callable[[str, list[str]], str] | None = None):
        self._repair_fn = repair_fn

    def parse(
        self,
        text: str,
        schema: Mapping[str, Any],
        *,
        correlation_id: str = "",
        allow_repair: bool = True,
    ) -> StructuredResult:
        errors: list[str] = []
        parsed: Any = None
        repaired = False

        parsed = extract_json(text)
        if parsed is None:
            errors = ["no JSON object found in model output"]
        else:
            errors = validate_json_schema(parsed, schema)

        if errors and allow_repair and self._repair_fn is not None:
            # One recovery attempt with explicit repair instructions.
            try:
                repaired_text = self._repair_fn(text, errors)
                repaired = True
                candidate = extract_json(repaired_text)
                if candidate is not None:
                    repair_errors = validate_json_schema(candidate, schema)
                    if not repair_errors:
                        parsed = candidate
                        errors = []
                    else:
                        errors = repair_errors
                        parsed = candidate
            except Exception as exc:  # noqa: BLE001 - recovery must not mask
                errors = errors + [f"repair attempt failed: {exc}"]

        if parsed is None:
            raise StructuredOutputError(
                "model output could not be parsed as JSON",
                context={
                    "correlation_id": correlation_id,
                    "errors": errors[:5],
                    "snippet": text[:200],
                },
            )

        data = parsed if isinstance(parsed, dict) else {"value": parsed}
        valid = not errors
        envelope = self._extract_envelope(data, schema)
        if not valid:
            # Invalid but parseable: keep data + explicit schema errors.
            return StructuredResult(
                data=data,
                valid=False,
                confidence=envelope["confidence"],
                evidence=envelope["evidence"],
                warnings=envelope["warnings"],
                missing=envelope["missing"],
                uncertainty=envelope["uncertainty"]
                or "output failed schema validation",
                raw_text=text,
                repaired=repaired,
                schema_errors=tuple(errors[:10]),
            )
        return StructuredResult(
            data=data,
            valid=True,
            confidence=envelope["confidence"],
            evidence=envelope["evidence"],
            warnings=envelope["warnings"],
            missing=envelope["missing"],
            uncertainty=envelope["uncertainty"],
            raw_text=text,
            repaired=repaired,
        )

    @staticmethod
    def _extract_envelope(
        data: Mapping[str, Any], schema: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Lift confidence/evidence/warnings/missing/uncertainty.

        Only *declared* schema properties are trusted as envelope
        fields (so a random ``confidence`` key inside user data without
        schema support is ignored rather than promoted).
        """
        declared = set(
            (schema.get("properties") or {}).keys()
        ) if isinstance(schema.get("properties"), Mapping) else set()

        confidence: float | None = None
        if "confidence" in declared and "confidence" in data:
            raw = data.get("confidence")
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                confidence = max(0.0, min(1.0, float(raw)))

        def str_tuple(key: str) -> tuple[str, ...]:
            if key not in declared or key not in data:
                return ()
            raw = data.get(key)
            if isinstance(raw, list):
                return tuple(str(x) for x in raw)
            if isinstance(raw, str) and raw:
                return (raw,)
            return ()

        uncertainty = None
        if "uncertainty" in declared and "uncertainty" in data:
            raw = data.get("uncertainty")
            if isinstance(raw, str) and raw.strip():
                uncertainty = raw.strip()
        if uncertainty is None:
            # Explicit uncertainty when the model provided none — we do
            # NOT invent confidence; absence is stated.
            uncertainty = (
                "model output did not include an uncertainty statement; "
                "confidence metadata unavailable"
            )
        if confidence is None and "confidence" in declared:
            uncertainty = (
                "model output did not include a confidence value; "
                + uncertainty
            )

        return {
            "confidence": confidence,
            "evidence": str_tuple("evidence"),
            "warnings": str_tuple("warnings"),
            "missing": str_tuple("missing"),
            "uncertainty": uncertainty,
        }

    @staticmethod
    def repair_instruction(errors: list[str]) -> str:
        """Standard repair prompt appended for the single retry."""
        joined = "; ".join(errors[:5])
        return (
            "Your previous reply was not valid JSON matching the required "
            f"schema ({joined}). Reply with ONLY a JSON object — no "
            "prose, no code fences — that satisfies the schema."
        )


def require_valid(result: StructuredResult, *, correlation_id: str = "") -> StructuredResult:
    """Raise ``SchemaValidationError`` unless the result is valid."""
    if not result.valid:
        raise SchemaValidationError(
            "structured output failed schema validation",
            context={
                "correlation_id": correlation_id,
                "errors": list(result.schema_errors[:5]),
            },
        )
    return result


__all__ = [
    "ENVELOPE_FIELDS",
    "OutputParser",
    "extract_json",
    "require_valid",
    "validate_json_schema",
]
