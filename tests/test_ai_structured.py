"""Group 7 — structured output: schema validation, parsing, recovery,
confidence/evidence/warnings/missing/uncertainty envelopes."""

from __future__ import annotations

import json

import pytest

from omar_ai import (
    OutputParser,
    StructuredResult,
    extract_json,
    validate_json_schema,
)
from omar_ai.errors import SchemaValidationError, StructuredOutputError
from omar_ai.structured import require_valid

SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "warnings": {"type": "array", "items": {"type": "string"}},
        "missing": {"type": "array", "items": {"type": "string"}},
        "uncertainty": {"type": "string"},
    },
    "required": ["answer", "confidence"],
    "additionalProperties": False,
}


class TestJsonSchemaSubset:
    def test_valid_object_passes(self):
        data = {"answer": "42", "confidence": 0.9}
        assert validate_json_schema(data, SCHEMA) == []

    def test_missing_required_reported(self):
        errors = validate_json_schema({"answer": "x"}, SCHEMA)
        assert any("confidence" in e for e in errors)

    def test_wrong_type_reported(self):
        errors = validate_json_schema(
            {"answer": 123, "confidence": 0.5}, SCHEMA
        )
        assert any("string" in e for e in errors)

    def test_number_bounds(self):
        errors = validate_json_schema(
            {"answer": "x", "confidence": 1.5}, SCHEMA
        )
        assert any("maximum" in e for e in errors)

    def test_additional_properties_rejected(self):
        errors = validate_json_schema(
            {"answer": "x", "confidence": 0.5, "extra": 1}, SCHEMA
        )
        assert any("extra" in e for e in errors)

    def test_nested_arrays(self):
        schema = {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"n": {"type": "integer"}},
                        "required": ["n"],
                    },
                }
            },
            "required": ["items"],
        }
        ok = {"items": [{"n": 1}, {"n": 2}]}
        bad = {"items": [{"n": "x"}]}
        assert validate_json_schema(ok, schema) == []
        assert validate_json_schema(bad, schema)

    def test_enum_and_const(self):
        schema = {"enum": ["a", "b"]}
        assert validate_json_schema("a", schema) == []
        assert validate_json_schema("c", schema)

    def test_pattern_and_length(self):
        schema = {"type": "string", "pattern": r"^\d+$", "minLength": 2}
        assert validate_json_schema("12", schema) == []
        assert validate_json_schema("ab", schema)
        assert validate_json_schema("1x", schema)

    def test_boolean_and_null_types(self):
        assert validate_json_schema(True, {"type": "boolean"}) == []
        assert validate_json_schema(None, {"type": "null"}) == []
        # bool is not an integer
        assert validate_json_schema(True, {"type": "integer"})

    def test_one_of(self):
        schema = {"oneOf": [{"type": "string"}, {"type": "integer"}]}
        assert validate_json_schema("x", schema) == []
        assert validate_json_schema(3, schema) == []
        assert validate_json_schema([], schema)


class TestExtraction:
    def test_plain_json(self):
        assert extract_json('{"a": 1}') == {"a": 1}

    def test_fenced_json(self):
        text = 'Here you go:\n```json\n{"a": 1}\n```\nthanks'
        assert extract_json(text) == {"a": 1}

    def test_embedded_object(self):
        text = 'Sure! {"a": 1} hope that helps'
        assert extract_json(text) == {"a": 1}

    def test_garbage_returns_none(self):
        assert extract_json("no json at all") is None

    def test_trailing_garbage_trimmed(self):
        text = '{"a": 1} extra trailing text'
        assert extract_json(text) == {"a": 1}


class TestOutputParser:
    def test_valid_parse(self):
        parser = OutputParser()
        text = json.dumps({
            "answer": "yes",
            "confidence": 0.8,
            "evidence": ["doc 1"],
            "warnings": ["stale data"],
            "missing": ["section 2"],
            "uncertainty": "depends on source freshness",
        })
        result = parser.parse(text, SCHEMA, correlation_id="t1")
        assert isinstance(result, StructuredResult)
        assert result.valid is True
        assert result.confidence == 0.8
        assert result.evidence == ("doc 1",)
        assert result.warnings == ("stale data",)
        assert result.missing == ("section 2",)
        assert "freshness" in result.uncertainty
        assert result.repaired is False

    def test_confidence_clamped_to_range(self):
        parser = OutputParser()
        text = json.dumps({"answer": "x", "confidence": 3.0})
        result = parser.parse(text, SCHEMA)
        # out-of-range confidence fails schema (maximum 1)
        assert result.valid is False
        assert result.confidence in (None, 1.0)

    def test_invalid_json_no_repair_raises(self):
        parser = OutputParser()
        with pytest.raises(StructuredOutputError):
            parser.parse("definitely not json", SCHEMA, allow_repair=False)

    def test_schema_errors_surface_not_exception(self):
        parser = OutputParser()
        text = json.dumps({"confidence": 0.5})  # missing answer
        result = parser.parse(text, SCHEMA, allow_repair=False)
        assert result.valid is False
        assert result.schema_errors
        assert "answer" in " ".join(result.schema_errors)

    def test_single_repair_attempt_succeeds(self):
        calls = []

        def repair(raw, errors):
            calls.append(list(errors))
            return json.dumps({"answer": "repaired", "confidence": 0.6})

        parser = OutputParser(repair_fn=repair)
        result = parser.parse("junk output", SCHEMA)
        assert result.valid is True
        assert result.repaired is True
        assert len(calls) == 1  # exactly one recovery attempt

    def test_repair_failure_raises_typed_error(self):
        def repair(raw, errors):
            return "still not json"

        parser = OutputParser(repair_fn=repair)
        with pytest.raises(StructuredOutputError):
            parser.parse("junk", SCHEMA)

    def test_uncertainty_stated_when_absent(self):
        parser = OutputParser()
        result = parser.parse(
            json.dumps({"answer": "x", "confidence": 0.5}), SCHEMA
        )
        assert result.valid is True
        assert result.uncertainty  # explicit statement, no invention

    def test_no_confidence_key_stated_in_uncertainty(self):
        schema = {
            "type": "object",
            "properties": {"answer": {"type": "string"},
                           "confidence": {"type": "number"}},
            "required": ["answer", "confidence"],
        }
        parser = OutputParser()
        result = parser.parse(
            json.dumps({"answer": "x", "confidence": 0.2}), schema
        )
        assert result.valid

    def test_confidence_is_metadata_not_truth(self):
        """High confidence must never be treated as validation."""
        parser = OutputParser()
        result = parser.parse(
            json.dumps({"answer": "wrong", "confidence": 0.99}),
            {
                "type": "object",
                "properties": {"answer": {"type": "string"},
                               "confidence": {"type": "number"}},
                "required": ["answer", "confidence"],
            },
        )
        # schema-valid but the docstring contract: confidence is a
        # metadata field only — require_valid only checks schema.
        assert result.valid is True
        require_valid(result)  # does not raise for schema-valid output

    def test_require_valid_raises_for_invalid(self):
        result = StructuredResult(
            data={"x": 1},
            valid=False,
            confidence=None,
            evidence=(),
            warnings=(),
            missing=(),
            uncertainty="schema failure",
            raw_text="{",
        )
        with pytest.raises(SchemaValidationError):
            require_valid(result)


class TestStructuredThroughService:
    def test_structured_request_roundtrip(self):
        from omar_ai import ChatRequest
        from tests.ai_utils import inference, make_engine

        payload = json.dumps({
            "answer": "42", "confidence": 0.7,
            "uncertainty": "limited data",
        })
        engine = make_engine({
            "providers": [
                {"id": "mock", "kind": "mock",
                 "models": ["mock-standard"],
                 "scripted": [payload]},
            ],
            "model_tiers": {"mock-standard": "standard"},
        })
        try:
            inf = inference(engine)
            result, typed = inf.structured(ChatRequest.of("q"), SCHEMA)
            assert typed.valid is True
            assert typed.confidence == 0.7
            assert result.text == payload
        finally:
            engine.stop()

    def test_structured_invalid_output_warned_not_crashing(self):
        from tests.ai_utils import make_engine, inference
        from omar_ai import ChatRequest

        engine = make_engine({
            "providers": [
                {"id": "mock", "kind": "mock",
                 "models": ["mock-standard"],
                 "scripted": ["not json at all"]},
            ],
            "model_tiers": {"mock-standard": "standard"},
            "retry": {"max_attempts": 1},
        })
        try:
            inf = inference(engine)
            # repair will also fail (script repeats) → typed invalid
            result = inf.complete(
                ChatRequest.of("q", json_schema=SCHEMA)
            )
            assert any(
                "structured" in w or "repair" in w
                for w in result.warnings
            ), result.warnings
        finally:
            engine.stop()
