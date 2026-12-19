"""Claim verification pipeline: statuses, evidence rules, AI caps."""

from __future__ import annotations

from evidence_utils import (
    close,
    make_evidence_engine,
    market_evidence,
    quote_claim,
    ts,
)

from omar_evidence import (
    ClaimCategory,
    EvidenceType,
    RelationshipType,
    VerificationStatus,
)


def test_verified_with_authoritative_primary_source(tmp_path):
    """Official+primary evidence, fresh, no contradiction → VERIFIED."""
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = mod.record_evidence(
            evidence_type=EvidenceType.REGULATORY_FILING,
            source_id="sec_edgar",
            payload={
                "filing_id": "0000320193-26-000123",
                "issuer": "equity:NASDAQ:AAPL",
                "period": "FY2025",
                "metric": "net_income",
                "value": "98000000000",
                "subject": "equity:NASDAQ:AAPL",
            },
            acquired_at=ts(-30),
            published_at=ts(-30),
            instrument_id="equity:NASDAQ:AAPL",
            currency="USD",
            subject="equity:NASDAQ:AAPL",
            metric="net_income",
            value="98000000000",
            period="FY2025",
            reporting_period="FY2025",
        )
        claim, _ = mod.claims.create(
            text="AAPL net income was 98000000000 in FY2025",
            category=ClaimCategory.FUNDAMENTAL,
            subject="equity:NASDAQ:AAPL",
            predicate="net_income",
            value="98000000000",
            currency="USD",
            period_start="2025-01-01T00:00:00+00:00",
            period_end="2025-12-31T23:59:59+00:00",
        )
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.status is VerificationStatus.VERIFIED
        assert rec.evidence_id in assessment.supporting_ids
        # persisted: claim row + assessment row + events
        assert mod.claims.get(claim.claim_id).verification_status \
            is VerificationStatus.VERIFIED
        stored = mod.verifier._store.latest_assessment(claim.claim_id)
        assert stored is not None
        assert stored.assessment_id == assessment.assessment_id
    finally:
        close(engine)


def test_insufficient_without_evidence(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        claim, _ = mod.claims.create(
            text="Mars will be colonised by 2030",
            category=ClaimCategory.PROVENANCE,
            subject="mars",
            predicate="colonisation",
        )
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.status is VerificationStatus.INSUFFICIENT_EVIDENCE
        assert assessment.needed
        assert "r9_insufficient_no_evidence" in assessment.rules_applied
    finally:
        close(engine)


def test_supported_but_not_verified_without_authority(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="aggregator", close="100.00")
        claim = quote_claim(mod)
        assessment = mod.verify_claim(claim, as_of=ts(0))
        # aggregator is not official+primary → capped below VERIFIED
        assert assessment.status in (
            VerificationStatus.SUPPORTED,
            VerificationStatus.STRONGLY_SUPPORTED,
        )
        assert assessment.status is not VerificationStatus.VERIFIED
        assert any("r12_requires_authoritative_source"
                   in r for r in assessment.rules_applied)
    finally:
        close(engine)


def test_contradicted_when_evidence_disagrees(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="aggregator", close="90.00")
        claim = quote_claim(mod, value="100.00")
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.status is VerificationStatus.CONTRADICTED
        assert assessment.contradicting_ids
        assert assessment.conflicts
        # conflict row exists and is open
        conf = mod.resolver.get(assessment.conflicts[0])
        assert conf.state.value in ("open", "explained")
        assert conf.competing_evidence
    finally:
        close(engine)


def test_disputed_when_support_and_contradiction_mix(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        # official source supports the claim; aggregator contradicts
        mod.record_evidence(
            evidence_type=EvidenceType.REGULATORY_FILING,
            source_id="sec_edgar",
            payload={"filing_id": "x-1", "issuer": "equity:NASDAQ:AAPL",
                     "period": "2026-12-17", "metric": "close",
                     "value": "100.00",
                     "subject": "equity:NASDAQ:AAPL"},
            acquired_at=ts(-30), published_at=ts(-30),
            instrument_id="equity:NASDAQ:AAPL",
            currency="USD", subject="equity:NASDAQ:AAPL",
            metric="close", value="100.00", period="2026-12-17",
            reporting_period="2026-12-17",
        )
        market_evidence(mod, source_id="aggregator", close="88.00")
        claim = quote_claim(mod, value="100.00")
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.status is VerificationStatus.DISPUTED
        assert assessment.supporting_ids and assessment.contradicting_ids
    finally:
        close(engine)


def test_look_ahead_evidence_excluded(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(
            mod, close="100.00",
            published=ts(60 * 24), acquired=ts(60 * 24))
        claim = quote_claim(mod)
        # evaluate yesterday: the future publication is invisible
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.status is VerificationStatus.INSUFFICIENT_EVIDENCE
        assert any("published_after_as_of" in str(e)
                   for e in assessment.excluded)
        assert "no_look_ahead" in assessment.rules_applied
        # now it is visible
        later = mod.verify_claim(claim, as_of=ts(60 * 24 + 60))
        assert later.status is not VerificationStatus.INSUFFICIENT_EVIDENCE
    finally:
        close(engine)


def test_expired_evidence_outdated(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(
            mod, close="100.00",
            published=ts(-60 * 24 * 40), acquired=ts(-60 * 24 * 40),
            valid_until="2026-11-01T00:00:00+00:00")
        claim = quote_claim(mod)
        assessment = mod.verify_claim(
            claim, as_of=ts(60 * 24 * 10))
        assert assessment.status is VerificationStatus.OUTDATED
        assert any("expired_before_as_of" in str(e)
                   for e in assessment.excluded)
    finally:
        close(engine)


def test_integrity_failure_invalidates_support(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = market_evidence(mod, close="100.00")
        # tamper with the stored payload while keeping the recorded
        # normalized_hash → integrity recheck must catch the mismatch
        from omar_evidence.store import SCHEMAS

        store = mod.verifier._store
        row_repo = store._repo(SCHEMAS[0])
        row_repo.update(rec.evidence_id,
                        {"payload": '{"close": "999999"}'})
        claim = quote_claim(mod)
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.status is VerificationStatus.INVALID_EVIDENCE
        assert any("integrity" in str(e) for e in assessment.excluded)
        # the tamper is recorded honestly on the record itself
        check = mod.evidence.verify_integrity(rec.evidence_id)
        assert check["ok"] is False
        assert check["status"] == "mismatch"
    finally:
        close(engine)


def test_subject_mismatch_not_applicable(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, instrument_id="crypto:BINANCE:BTC",
                        close="100.00")
        claim = quote_claim(mod)  # about AAPL
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.status is VerificationStatus.NOT_APPLICABLE
    finally:
        close(engine)


def test_ai_extracted_claim_cannot_self_verify(tmp_path):
    """Model-origin evidence alone never reaches VERIFIED."""
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        # two model-origin observations agreeing — still capped
        for i, src in enumerate(("model_a", "model_b")):
            mod.sources.register(src, source_type="system")
            mod.record_evidence(
                evidence_type=EvidenceType.MODEL_HYPOTHESIS,
                source_id=src,
                payload={"subject": "equity:NASDAQ:AAPL",
                         "metric": "close", "value": "100.00",
                         "ts": "2026-12-17T21:00:00+00:00"},
                acquired_at=ts(-30), published_at=ts(-30),
                instrument_id="equity:NASDAQ:AAPL",
                currency="USD",
                subject="equity:NASDAQ:AAPL",
                metric="close", value="100.00",
                period="2026-12-17", reporting_period="2026-12-17",
            )
        claim = quote_claim(mod)
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.status is not VerificationStatus.VERIFIED
        assert assessment.status in (
            VerificationStatus.SUPPORTED,
            VerificationStatus.STRONGLY_SUPPORTED,
        )
        assert any("r11_ai_cannot_self_verify" in r
                   for r in assessment.rules_applied)
    finally:
        close(engine)


def test_corroboration_requires_established_independence(tmp_path):
    """Two aggregator copies sharing upstream → not STRONG, not VERIFIED."""
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.sources.register("copy_a", source_type="aggregator")
        mod.sources.register("copy_b", source_type="aggregator")
        # both reproduce the same wire report
        mod.dependencies.declare(
            "copy_a", "wire_origin", basis="reprints wire report")
        mod.dependencies.declare(
            "copy_b", "wire_origin", basis="reprints wire report")
        for src in ("copy_a", "copy_b"):
            market_evidence(mod, source_id=src, close="100.00")
        claim = quote_claim(mod)
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.status is not VerificationStatus.VERIFIED
        indep = assessment.independence
        assert indep["shared_upstream_pairs"] >= 1
        # corroboration must not count both copies
        from omar_evidence.verification import ClaimVerifier
        greedy = ClaimVerifier._greedy_independent_count(
            mod.verifier, ["copy_a", "copy_b"], indep)
        assert greedy == 1
    finally:
        close(engine)


def test_evidence_graph_links_supports(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="aggregator", close="100.00")
        claim = quote_claim(mod)
        assessment = mod.verify_claim(claim, as_of=ts(0))
        assert assessment.supporting_ids
        edges = mod.graph.edges(claim.claim_id, direction="in")
        assert any(e.rel_type is RelationshipType.SUPPORTS
                   for e in edges)
        chain = mod.graph.chain_for_claim(claim.claim_id)
        assert assessment.supporting_ids[0] in chain["evidence_chain"]
    finally:
        close(engine)


def test_assessment_persisted_before_events(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        seen: list[tuple[str, bool]] = []

        def handler(event):
            # on claim.assessed, the assessment row must already exist
            if event.topic == "claim.assessed":
                store = mod.verifier._store
                aid = event.get("assessment_id")
                found = store.get_assessment(aid) is not None
                seen.append((event.topic, found))

        engine.events.subscribe("claim.assessed", handler)
        market_evidence(mod, source_id="aggregator", close="100.00")
        claim = quote_claim(mod)
        mod.verify_claim(claim, as_of=ts(0))
        assert seen, "claim.assessed not emitted"
        assert all(ok for _, ok in seen)
    finally:
        close(engine)
