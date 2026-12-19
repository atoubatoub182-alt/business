"""Confidence assessment: dimensions, policies, degradation rules."""

from __future__ import annotations

from evidence_utils import close, make_evidence_engine, market_evidence, quote_claim

from omar_evidence import ConfidenceAssessmentService, EvidencePolicyRegistry


def test_dimensions_visible_with_bases():
    svc = ConfidenceAssessmentService(EvidencePolicyRegistry())
    ctx = {
        "source_reliability_values": [0.8, 0.6],
        "integrity_fraction": 1.0,
        "directness_fraction": 0.5,
        "newest_support_age_days": 1.0,
        "stale": False,
        "support_count": 2,
        "contradiction_count": 0,
        "corroboration": 2,
        "independence_value": 1.0,
        "independence_note": "1/1 pairs independent",
        "conflict_severities": [],
        "unresolved_conflicts": 0,
        "temporal_match_fraction": 1.0,
        "scope_gaps": [],
        "model_only": False,
        "authority": True,
    }
    out = svc.assess(ctx)
    assert out.overall is not None
    assert 0.0 <= out.overall <= 1.0
    for name in ("source_reliability", "evidence_integrity",
                 "directness", "freshness", "claim_support",
                 "independent_corroboration", "contradiction_severity",
                 "temporal_relevance"):
        dim = out.dimensions[name]
        assert "value" in dim and "basis" in dim, name
    d = out.as_dict()
    assert d["policy_version"] == "1.0"
    assert isinstance(d["dimensions"], dict)


def test_overall_withheld_when_dimensions_missing():
    svc = ConfidenceAssessmentService(EvidencePolicyRegistry())
    out = svc.assess({"support_count": 1, "contradiction_count": 0})
    assert out.overall is None  # fewer than min_dimensions assessed
    assert any("withheld" in a for a in out.assumptions)
    # None dimensions are excluded, not zero-filled
    assert out.dimensions["source_reliability"]["value"] is None


def test_confidence_degrades_with_shared_upstream():
    svc = ConfidenceAssessmentService(EvidencePolicyRegistry())
    strong = svc.assess({
        "support_count": 2, "contradiction_count": 0,
        "independence_value": 1.0, "corroboration": 2,
        "integrity_fraction": 1.0, "directness_fraction": 1.0,
        "source_reliability_values": [0.9, 0.9],
        "newest_support_age_days": 1, "stale": False,
        "temporal_match_fraction": 1.0,
    })
    weak = svc.assess({
        "support_count": 2, "contradiction_count": 0,
        "independence_value": 0.0, "corroboration": 1,
        "integrity_fraction": 1.0, "directness_fraction": 1.0,
        "source_reliability_values": [0.9, 0.9],
        "newest_support_age_days": 1, "stale": False,
        "temporal_match_fraction": 1.0,
    })
    assert strong.overall is not None and weak.overall is not None
    assert weak.overall < strong.overall
    assert any("not counted as independent" in a
               for a in weak.assumptions)


def test_contradictions_reduce_contradiction_dimension():
    svc = ConfidenceAssessmentService(EvidencePolicyRegistry())
    clean = svc.assess({
        "support_count": 1, "contradiction_count": 0,
        "conflict_severities": [], "unresolved_conflicts": 0,
        "integrity_fraction": 1.0, "directness_fraction": 1.0,
        "source_reliability_values": [0.7],
        "newest_support_age_days": 1, "stale": False,
        "temporal_match_fraction": 1.0, "independence_value": None,
    })
    disputed = svc.assess({
        "support_count": 1, "contradiction_count": 1,
        "conflict_severities": ["high"], "unresolved_conflicts": 1,
        "integrity_fraction": 1.0, "directness_fraction": 1.0,
        "source_reliability_values": [0.7],
        "newest_support_age_days": 1, "stale": False,
        "temporal_match_fraction": 1.0, "independence_value": None,
    })
    c1 = clean.dimensions["contradiction_severity"]["value"]
    c2 = disputed.dimensions["contradiction_severity"]["value"]
    assert c2 < c1
    assert c2 == 0.0  # high severity unresolved


def test_policy_versions_and_custom_weights():
    reg = EvidencePolicyRegistry()
    from omar_evidence import ConfidencePolicy
    reg.register_confidence(ConfidencePolicy(
        version="2.0-test",
        weights={"claim_support": 1.0},
        min_dimensions=1,
    ))
    svc = ConfidenceAssessmentService(reg)
    out = svc.assess({"support_count": 2}, policy_version="2.0-test")
    assert out.policy_version == "2.0-test"
    assert out.overall == 1.0  # single-dimension policy
    # unknown version raises
    from omar_evidence import PolicyNotFoundError
    try:
        svc.assess({}, policy_version="9.9")
        raise AssertionError("expected PolicyNotFoundError")
    except PolicyNotFoundError:
        pass


def test_end_to_end_confidence_on_claim(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.sources.register("wire_x", source_type="aggregator",
                             official=False, primary=False)
        mod.reliability.observe(
            "wire_x", "authenticity", value=0.7, kind="measured")
        mod.reliability.observe(
            "wire_x", "traceability", value=0.6, kind="measured")
        mod.reliability.observe(
            "wire_x", "timeliness", value=0.9, kind="measured")
        market_evidence(mod, source_id="wire_x", close="100.00")
        claim = quote_claim(mod)
        assessment = mod.verify_claim(claim, as_of=ts0())
        dims = assessment.dimensions
        assert dims["claim_support"]["value"] == 0.5  # one support
        assert dims["evidence_integrity"]["value"] == 1.0
        assert dims["source_reliability"]["value"] is not None
        # stored on the claim too
        stored = mod.claims.get(claim.claim_id)
        assert stored.confidence is not None
        assert stored.confidence["policy_version"] == "1.0"
    finally:
        close(engine)


def ts0():
    from datetime import datetime, timezone
    return datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
