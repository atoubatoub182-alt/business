"""Phase 1.6 foundation: models, identifiers, hashes, timestamps."""

from __future__ import annotations

import pytest

from memory_utils import NOW, ts

from omar_memory import (
    AdmissionPolicy,
    AnalysisType,
    ChangeKind,
    ContextLabel,
    EntityType,
    EventCategory,
    FactDataType,
    IdentityState,
    KnowledgeAnalysis,
    KnowledgeAssessment,
    KnowledgeCollection,
    KnowledgeEntity,
    KnowledgeEvent,
    KnowledgeFact,
    KnowledgeObservation,
    KnowledgePolicy,
    KnowledgeRelationship,
    KnowledgeRevision,
    KnowledgeSourceRef,
    KnowledgeEvidenceRef,
    MergeState,
    ObservationKind,
    RelationshipType,
    ResolutionMethod,
    ResolutionState,
    RetrievalMethod,
    ReviewState,
    TemporalMode,
    RetentionClass,
    content_hash,
    normalize_identifier,
    normalize_name,
    normalize_token,
    normalize_verification_state,
    utcnow_iso,
)


class TestTimestamps:
    def test_utcnow_is_aware_iso(self):
        s = utcnow_iso()
        assert s.endswith("+00:00")

    def test_model_rejects_naive_timestamps(self):
        with pytest.raises(ValueError, match="naive"):
            KnowledgeEvent.create(
                EventCategory.OTHER, "t", "2026-01-01T00:00:00")

    def test_z_suffix_normalizes(self):
        ev = KnowledgeEvent.create(
            EventCategory.OTHER, "t", "2026-01-01T00:00:00Z")
        assert ev.occurred_at.endswith("+00:00")

    def test_invalid_timestamp_rejected(self):
        with pytest.raises(ValueError, match="invalid timestamp"):
            KnowledgeEvent.create(EventCategory.OTHER, "t", "not-a-date")


class TestEntityModel:
    def test_create_sets_norm_and_id(self):
        e = KnowledgeEntity.create(EntityType.COMPANY, "Apple Inc.")
        assert e.norm_name == "apple"
        assert e.entity_id.startswith("ent-")
        assert len(e.entity_id) == 36

    def test_deterministic_id_for_same_identity(self):
        a = KnowledgeEntity.create(EntityType.COMPANY, "Apple Inc.",
                                   country="US")
        b = KnowledgeEntity.create(EntityType.COMPANY, "Apple Inc.",
                                   country="US")
        assert a.entity_id == b.entity_id

    def test_country_changes_id(self):
        a = KnowledgeEntity.create(EntityType.COMPANY, "Apple",
                                   country="US")
        b = KnowledgeEntity.create(EntityType.COMPANY, "Apple",
                                   country="FR")
        assert a.entity_id != b.entity_id

    def test_legal_suffixes_folded(self):
        assert normalize_name("Apple Inc.") == "apple"
        assert normalize_name("Microsoft Corporation") == \
            "microsoft"
        assert normalize_name("Berkshire Hathaway Inc") == \
            "berkshire hathaway"

    def test_diacritics_folded(self):
        assert normalize_name("Société Générale") == \
            normalize_token("Societe Generale")

    def test_empty_name_rejected(self):
        with pytest.raises(ValueError):
            KnowledgeEntity.create(EntityType.COMPANY, "   ")

    def test_identity_confidence_bounds(self):
        with pytest.raises(ValueError, match="identity_confidence"):
            KnowledgeEntity.create(EntityType.COMPANY, "X",
                                   metadata={}).with_updates(
                identity_confidence=1.5)

    def test_content_digest_changes_with_version(self):
        e = KnowledgeEntity.create(EntityType.COMPANY, "X")
        d1 = e.content_digest
        d2 = e.with_updates().content_digest
        assert d1 != d2

    def test_metadata_must_be_json_safe(self):
        with pytest.raises(TypeError):
            KnowledgeEntity.create(EntityType.COMPANY, "X",
                                   metadata={"bad": object()})


class TestFactModel:
    def test_decimal_fact(self):
        f = KnowledgeFact.create("ent-x", "financial.revenue",
                                 "98000000000",
                                 data_type=FactDataType.DECIMAL,
                                 currency="usd")
        assert f.value_decimal == 98000000000
        assert f.currency == "USD"

    def test_missing_decimal_is_none_not_zero(self):
        f = KnowledgeFact.create("ent-x", "financial.revenue", None,
                                 data_type=FactDataType.DECIMAL)
        assert f.object_value is None
        assert f.value_decimal is None

    def test_invalid_decimal_rejected(self):
        with pytest.raises(ValueError, match="decimal fact value"):
            KnowledgeFact.create("ent-x", "p", "not-a-number",
                                 data_type=FactDataType.DECIMAL)

    def test_predicate_normalized_to_lowercase(self):
        f = KnowledgeFact.create("ent-x", "Financial.Revenue", "1")
        assert f.predicate == "financial.revenue"

    def test_predicate_whitespace_rejected(self):
        with pytest.raises(ValueError):
            KnowledgeFact.create("ent-x", "   ", "1")

    def test_validity_interval_sanity(self):
        with pytest.raises(ValueError, match="valid_to"):
            KnowledgeFact.create(
                "ent-x", "p", "1", valid_from=ts(10),
                valid_to=ts(-10))

    def test_verification_state_vocabulary(self):
        f = KnowledgeFact.create("ent-x", "p", "1",
                                 verification_state="disputed")
        assert f.verification_state == "disputed"
        with pytest.raises(ValueError, match="unknown verification"):
            KnowledgeFact.create("ent-x", "p", "1",
                                verification_state="totally_true")

    def test_normalize_verification_helper(self):
        assert normalize_verification_state(None) == "unverified"
        assert normalize_verification_state("VERIFIED") == "verified"

    def test_is_valid_at(self):
        f = KnowledgeFact.create("ent-x", "p", "1",
                                 valid_from=ts(-100),
                                 valid_to=ts(100))
        assert f.is_valid_at(ts(0)) is True
        assert f.is_valid_at(ts(200)) is False
        assert f.is_valid_at(ts(-200)) is False

    def test_value_over_4096_rejected(self):
        with pytest.raises(ValueError, match="4096"):
            KnowledgeFact.create("ent-x", "p", "x" * 5000)


class TestRelationshipModel:
    def test_rel_type_uppercased(self):
        r = KnowledgeRelationship.create("a", "b", "listed_on")
        assert r.rel_type == "LISTED_ON"

    def test_custom_rel_type_allowed(self):
        r = KnowledgeRelationship.create("a", "b", "REFERENCES_BENCHMARK")
        assert r.rel_type == "REFERENCES_BENCHMARK"

    def test_invalid_rel_type_rejected(self):
        with pytest.raises(ValueError):
            KnowledgeRelationship.create("a", "b", "has spaces here!!")

    def test_self_edge_rejected(self):
        with pytest.raises(ValueError, match="self"):
            KnowledgeRelationship.create("a", "a", "OWNS")

    def test_significant_types_set(self):
        assert "OWNS" in __import__(
            "omar_memory").SIGNIFICANT_RELATIONSHIPS
        assert "RELATED_TO" not in __import__(
            "omar_memory").SIGNIFICANT_RELATIONSHIPS


class TestEventModel:
    def test_dedup_key_deterministic(self):
        a = KnowledgeEvent.create(EventCategory.EARNINGS_RELEASE,
                                  "Q4", ts(-100))
        b = KnowledgeEvent.create(EventCategory.EARNINGS_RELEASE,
                                  "Q4", ts(-100))
        assert a.dedup_key == b.dedup_key
        assert a.event_id == b.event_id

    def test_different_time_different_dedup(self):
        a = KnowledgeEvent.create(EventCategory.EARNINGS_RELEASE,
                                  "Q4", ts(-100))
        b = KnowledgeEvent.create(EventCategory.EARNINGS_RELEASE,
                                  "Q4", ts(-50))
        assert a.dedup_key != b.dedup_key

    def test_title_required(self):
        with pytest.raises(ValueError, match="title"):
            KnowledgeEvent.create(EventCategory.OTHER, " ", ts(0))


class TestAnalysisModel:
    def test_analysis_never_becomes_fact_type(self):
        a = KnowledgeAnalysis.create(AnalysisType.VALUATION, "DCF",
                                     subject_ids=("ent-x",))
        assert a.analysis_id.startswith("ana-")
        assert a.verification_state == "unverified"

    def test_bad_verification_state_rejected(self):
        with pytest.raises(ValueError):
            KnowledgeAnalysis.create(AnalysisType.VALUATION, "t",
                                    verification_state="gospel")

    def test_evaluated_at_required(self):
        with pytest.raises(ValueError):
            KnowledgeAnalysis.create(AnalysisType.VALUATION, "t",
                                    evaluated_at="yesterday")


class TestObservationModel:
    def test_create_and_digest(self):
        o = KnowledgeObservation.create(
            ObservationKind.DIAGNOSTIC, "provider:mock",
            "latency_ms", "42")
        assert o.observation_id.startswith("obs-")
        assert len(o.content_digest) == 64

    def test_kind_coercion(self):
        o = KnowledgeObservation.create("diagnostic", "s", "m", "1")
        assert o.kind is ObservationKind.DIAGNOSTIC


class TestCollectionsAndPolicy:
    def test_collection_id_deterministic(self):
        a = KnowledgeCollection.create("AI Research")
        b = KnowledgeCollection.create("AI Research")
        assert a.collection_id == b.collection_id

    def test_policy_id(self):
        p = KnowledgePolicy(kind="admission", version="1.0",
                            definition={"fact": "require_evidence"})
        assert p.policy_id == "admission@1.0"

    def test_policy_requires_version(self):
        with pytest.raises(ValueError, match="version"):
            KnowledgePolicy(kind="x", version="", definition={})


class TestRevisionAndAssessment:
    def test_revision_snapshot_json_safe(self):
        r = KnowledgeRevision.create("fact", "fact-x", 2,
                                     ChangeKind.CORRECTED,
                                     {"v": "old"})
        assert r.revision_id.startswith("rev-")
        assert r.snapshot == {"v": "old"}

    def test_assessment_bounds(self):
        with pytest.raises(ValueError, match=r"\[0, 1\]"):
            KnowledgeAssessment(confidence=2.0)

    def test_assessment_default_ok(self):
        a = KnowledgeAssessment()
        assert a.confidence is None and a.method == "unknown"


class TestEnumCoercion:
    def test_entity_type(self):
        assert EntityType.coerce("COMPANY") is EntityType.COMPANY

    def test_temporal_mode_aliases(self):
        assert TemporalMode.coerce("valid_time") is \
            TemporalMode.VALID_TIME
        assert TemporalMode.coerce("system") is \
            TemporalMode.SYSTEM_TIME

    def test_context_label_values(self):
        assert ContextLabel.VERIFIED_FACT.value == "VERIFIED FACT"
        assert ContextLabel.AI_HYPOTHESIS.value == \
            "AI-GENERATED HYPOTHESIS"

    def test_retention_classes(self):
        assert RetentionClass.coerce("permanent") is \
            RetentionClass.PERMANENT

    def test_admission_policy_values(self):
        assert AdmissionPolicy.REQUIRE_EVIDENCE.value == \
            "require_evidence"

    def test_resolution_enums(self):
        assert ResolutionState.AMBIGUOUS.value == "ambiguous"
        assert ResolutionMethod.EXACT_NAME.value == "exact_name"
        assert MergeState.REVERTED.value == "reverted"

    def test_review_states(self):
        assert ReviewState.PENDING.value == "pending"

    def test_change_kinds(self):
        assert ChangeKind.HISTORICAL_REVISION.value == \
            "historical_revision"

    def test_retrieval_methods(self):
        assert RetrievalMethod.LEXICAL_FTS5.value == "lexical_fts5"


class TestIdentifiers:
    def test_ticker_uppercased(self):
        assert normalize_identifier("ticker", "aapl") == "AAPL"

    def test_cik_zero_padded(self):
        assert normalize_identifier("cik", "320193") == "0000320193"

    def test_isin_stripped(self):
        assert normalize_identifier("isin", "us0378331005") == \
            "US0378331005"

    def test_source_ref_dict(self):
        s = KnowledgeSourceRef(source_id="sec_edgar",
                               source_ref="https://x/1")
        assert s.as_dict()["source_id"] == "sec_edgar"

    def test_evidence_ref_dict(self):
        e = KnowledgeEvidenceRef(evidence_id="ev-1", claim_id="clm-1")
        assert e.as_dict()["claim_id"] == "clm-1"


class TestContentHash:
    def test_stable_hash(self):
        assert content_hash({"a": 1}) == content_hash({"a": 1})

    def test_order_independent(self):
        assert content_hash({"a": 1, "b": 2}) == \
            content_hash({"b": 2, "a": 1})

    def test_different_content_different_hash(self):
        assert content_hash({"a": 1}) != content_hash({"a": 2})
