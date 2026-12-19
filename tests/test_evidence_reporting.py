"""Verification reports: 16 sections, JSON safety, honest summaries."""

from __future__ import annotations

import json

from evidence_utils import (
    close,
    make_evidence_engine,
    market_evidence,
    quote_claim,
    ts,
)

from omar_evidence import (
    VerificationReport,
    report_from_assessment,
)


def _assess(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    market_evidence(mod, source_id="aggregator", close="100.00")
    claim = quote_claim(mod)
    assessment = mod.verify_claim(claim, as_of=ts(0))
    return engine, mod, assessment


def test_report_has_all_required_sections(tmp_path):
    engine, mod, assessment = _assess(tmp_path)
    try:
        report = report_from_assessment(assessment)
        assert report.missing_sections() == []
        # the 16 required content blocks
        assert report.claim["claim_id"] == assessment.claim_id
        assert report.status
        assert report.assessment_timestamp
        assert report.as_of
        assert report.applicable_period
        assert isinstance(report.supporting_evidence, list)
        assert isinstance(report.contradicting_evidence, list)
        assert isinstance(report.source_identities, list)
        assert "pairs" in report.source_independence or \
            report.source_independence == {}
        assert report.evidence_freshness is not None
        assert isinstance(report.conflicts, list)
        assert report.confidence_dimensions
        assert report.rules_applied
        assert isinstance(report.excluded_evidence, list)
        assert isinstance(report.remaining_uncertainty, list)
        assert isinstance(report.additional_evidence_needed, list)
        assert report.traceability["policy_version"] == "1.0"
    finally:
        close(engine)


def test_report_json_serializable(tmp_path):
    engine, mod, assessment = _assess(tmp_path)
    try:
        report = report_from_assessment(assessment)
        raw = json.dumps(report.as_dict(), sort_keys=True)
        assert len(raw) > 100
        back = json.loads(raw)
        assert back["verification_status"] == assessment.status.value
        # summary is plain text, no fabrication
        summary = report.summary()
        assert isinstance(summary, str)
        assert assessment.status.value.upper() in summary.upper()
        assert assessment.claim_id in summary
    finally:
        close(engine)


def test_report_lists_sources_and_exclusions(tmp_path):
    engine, mod, assessment = _assess(tmp_path)
    try:
        report = report_from_assessment(assessment)
        source_ids = [s["source_id"] for s in report.source_identities]
        assert "aggregator" in source_ids
        # aggregator row honestly shows official/primary False
        agg = next(s for s in report.source_identities
                   if s["source_id"] == "aggregator")
        assert agg["official"] is False
        assert agg["primary"] is False
        # rules include the deterministic marker
        assert "step15_state_assigned" in report.rules_applied
        assert "no model participated" in report.as_dict()[
            "traceability"]["scoring_note"]
    finally:
        close(engine)


def test_report_from_fresh_assessment_without_report_payload():
    from omar_evidence import VerificationAssessment
    from datetime import datetime, timezone
    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    a = VerificationAssessment(
        assessment_id="asr-x", claim_id="clm-x",
        status="supported", as_of=now, assessed_at=now,
        policy_version="1.0")
    try:
        VerificationReport.from_assessment(a)
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "no stored report" in str(exc)


def test_summary_never_overstates(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        claim, _ = mod.claims.create(
            text="unbacked", category="provenance",
            subject="s", predicate="p")
        assessment = mod.verify_claim(claim, as_of=ts(0))
        report = report_from_assessment(assessment)
        summary = report.summary()
        assert "INSUFFICIENT_EVIDENCE" in summary.upper()
        assert "Confidence withheld" in summary
        # no invented sources in an empty report
        assert report.supporting_evidence == []
        assert report.source_identities == []
    finally:
        close(engine)
