"""Ingestion pipeline: idempotency, partial success, policies,
evidence/acquisition integration."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import DEFAULT_ADMISSION_POLICIES, AdmissionPolicy


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestBatchBasics:
    def test_batch_partial_success(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge({"kind": "batch", "items": [
            {"kind": "entity", "entity_type": "company",
             "canonical_name": "New Corp", "country": "US"},
            {"kind": "entity"},                     # invalid: no name
            {"kind": "totally_bogus"},              # invalid kind
            {"kind": "event", "event_type": "other",
             "title": "ok", "occurred_at": ts(-100)},
        ]})
        assert report.status == "partial"
        assert report.accepted == 2
        assert report.rejected == 2
        assert len(report.errors) >= 2

    def test_report_persisted(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge(
            {"kind": "event", "event_type": "other",
             "title": "persisted", "occurred_at": ts(-50)})
        row = mod.ingestion._store.get_ingestion_batch(
            report.batch_id)
        assert row is not None
        assert row["status"] == report.status

    def test_failed_batch_when_all_rejected(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge([{"kind": "entity"}])
        assert report.status == "failed"
        assert report.accepted == 0

    def test_empty_batch(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge({"kind": "batch", "items": []})
        assert report.status == "failed"

    def test_unknown_kind_rejected(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge({"kind": "vibe"})
        assert report.rejected == 1
        assert "unknown kind" in report.errors[0]["error"]


class TestIdempotency:
    def test_entity_reingest_duplicates(self, env):
        _, mod, ids = env
        payload = {"kind": "entity", "entity_type": "company",
                   "canonical_name": "Idem Corp", "country": "US"}
        r1 = mod.ingest_knowledge(payload)
        r2 = mod.ingest_knowledge(payload)
        assert r1.accepted == 1
        assert r2.duplicates == 1
        assert r2.accepted == 0

    def test_event_reingest_dedup(self, env):
        _, mod, ids = env
        payload = {"kind": "event", "event_type": "corporate_action",
                   "title": "2:1 split", "occurred_at": ts(-200)}
        r1 = mod.ingest_knowledge(payload)
        r2 = mod.ingest_knowledge(payload)
        assert r1.accepted == 1
        assert r2.duplicates == 1

    def test_instrument_link_idempotent(self, env):
        _, mod, ids = env
        payload = {"kind": "instrument",
                   "instrument_id": "equity:NYSE:IBM"}
        r1 = mod.ingest_knowledge(payload)
        r2 = mod.ingest_knowledge(payload)
        assert r1.accepted == 1
        assert r2.duplicates == 1


class TestFactsThroughIngestion:
    def test_fact_without_evidence_rejected_by_default(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge(
            {"kind": "fact", "subject": ids["apple"],
             "predicate": "financial.revenue", "value": "1"})
        assert report.rejected == 1
        assert "require" in report.items[0]["reason"]

    def test_fact_with_evidence_accepted(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge(
            {"kind": "fact", "subject": ids["apple"],
             "predicate": "financial.revenue",
             "value": "400000000000", "data_type": "decimal",
             "currency": "USD",
             "evidence": ["ev-abc"]})
        assert report.accepted == 1
        fact_id = report.items[0]["object_id"]
        f = mod.facts.get(fact_id)
        assert f.evidence_refs[0].evidence_id == "ev-abc"

    def test_fact_duplicate_reingest(self, env):
        _, mod, ids = env
        payload = {"kind": "fact", "subject": ids["apple"],
                   "predicate": "financial.revenue",
                   "value": "400000000000", "data_type": "decimal",
                   "evidence": ["ev-abc"]}
        r1 = mod.ingest_knowledge(payload)
        r2 = mod.ingest_knowledge(payload)
        assert r2.duplicates == 1

    def test_fact_ambiguous_subject_flagged(self, env):
        _, mod, ids = env
        # two entities same name → subject resolution ambiguous when
        # caller passes subject_name instead of id
        mod.create_entity("company", "Dupl", country="US")
        mod.create_entity("company", "Dupl", country="JP")
        report = mod.ingest_knowledge(
            {"kind": "fact", "subject": "ent-not-real-id-0000",
             "subject_name": "Dupl",
             "predicate": "p", "value": "1",
             "evidence": ["ev-1"]})
        assert report.ambiguous == 1

    def test_review_policy_stores_pending(self, env):
        _, mod, ids = env
        mod.ingestion.set_policy("fact",
                                 AdmissionPolicy.REQUIRE_REVIEW)
        report = mod.ingest_knowledge(
            {"kind": "fact", "subject": ids["apple"],
             "predicate": "p", "value": "1",
             "evidence": ["ev-1"]})
        assert report.accepted == 1
        assert report.items[0]["status"] == "pending"
        f = mod.facts.get(report.items[0]["object_id"])
        assert f.review_state.value == "pending"

    def test_reject_policy(self, env):
        _, mod, ids = env
        mod.ingestion.set_policy("fact", AdmissionPolicy.REJECT)
        report = mod.ingest_knowledge(
            {"kind": "fact", "subject": ids["apple"],
             "predicate": "p", "value": "1",
             "evidence": ["ev-1"]})
        assert report.rejected == 1


class TestRelationshipsThroughIngestion:
    def test_relationship_created(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge(
            {"kind": "relationship", "from": ids["apple"],
             "to": ids["nasdaq"], "rel_type": "LISTED_ON",
             "evidence": ["ev-1"]})
        assert report.accepted == 1

    def test_relationship_missing_fields(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge(
            {"kind": "relationship", "from": ids["apple"]})
        assert report.rejected == 1

    def test_relationship_no_evidence_rejected(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge(
            {"kind": "relationship", "from": ids["apple"],
             "to": ids["nasdaq"], "rel_type": "OWNS"})
        assert report.rejected == 1
        assert "evidence" in report.items[0]["reason"]


class TestEventsAndAnalysesThroughIngestion:
    def test_event_dedup_in_batch(self, env):
        _, mod, ids = env
        item = {"kind": "event", "event_type": "earnings_release",
                "title": "Q1", "occurred_at": ts(-300)}
        report = mod.ingest_knowledge({"kind": "batch",
                                       "items": [item, dict(item)]})
        assert report.accepted == 1
        assert report.duplicates == 1

    def test_analysis_created(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge(
            {"kind": "analysis", "analysis_type": "valuation",
             "title": "ingested dcf", "subject_ids": [ids["apple"]],
             "methodology_version": "dcf-v1"})
        assert report.accepted == 1

    def test_analysis_missing_fields(self, env):
        _, mod, ids = env
        report = mod.ingest_knowledge({"kind": "analysis",
                                       "title": "no type"})
        assert report.rejected == 1


class TestEvidenceAndAcquisitionIntegration:
    def test_fact_with_real_evidence_and_verification(self, env):
        engine, mod, ids = env
        ev = engine.get_service("evidence.registry")
        claims = engine.get_service("claims.registry")
        rec, _ = ev.record(
            evidence_type="regulatory_filing", source_id="sec_edgar",
            payload={"filing_id": "f-1", "issuer": ids["apple"],
                     "period": "FY2025", "metric": "revenue",
                     "value": "400000000000",
                     "subject": ids["apple"]},
            acquired_at=ts(-30), published_at=ts(-30),
            subject=ids["apple"], metric="revenue",
            value="400000000000", period="FY2025",
            reporting_period="FY2025", currency="USD")
        claim, _ = claims.create(
            text="revenue 400B FY2025", category="fundamental",
            subject=ids["apple"], predicate="revenue",
            value="400000000000", currency="USD",
            period_start="2025-01-01T00:00:00+00:00",
            period_end="2025-12-31T23:59:59+00:00")
        report = mod.ingest_knowledge(
            {"kind": "fact", "subject": ids["apple"],
             "predicate": "financial.revenue",
             "value": "400000000000", "data_type": "decimal",
             "currency": "USD",
             "evidence": [rec.evidence_id],
             "claims": [claim.claim_id]})
        assert report.accepted == 1
        f = mod.facts.get(report.items[0]["object_id"])
        assert f.claim_refs == (claim.claim_id,)

    def test_ingest_from_acquisition_instrument(self, env):
        _, mod, ids = env
        r1 = mod.ingest_knowledge(
            {"kind": "instrument",
             "instrument_id": "cryptocurrency:COINGECKO:BTC"})
        assert r1.accepted == 1
        # acquire-format id resolved as verified identifier
        found = mod.entities.find_by_identifier(
            "instrument", "cryptocurrency:COINGECKO:BTC")
        assert len(found) == 1


class TestDefaults:
    def test_default_policies_documented(self):
        assert DEFAULT_ADMISSION_POLICIES["fact"] is \
            AdmissionPolicy.REQUIRE_EVIDENCE
        assert DEFAULT_ADMISSION_POLICIES["entity"] is \
            AdmissionPolicy.STORE_IMMEDIATELY
        assert DEFAULT_ADMISSION_POLICIES["event"] is \
            AdmissionPolicy.STORE_UNVERIFIED

    def test_policy_setter(self, env):
        _, mod, ids = env
        mod.ingestion.set_policy("event", AdmissionPolicy.REJECT)
        report = mod.ingest_knowledge(
            {"kind": "event", "event_type": "other",
             "title": "x", "occurred_at": ts(0)})
        assert report.rejected == 1
        mod.ingestion.set_policy("event",
                                 AdmissionPolicy.STORE_UNVERIFIED)
