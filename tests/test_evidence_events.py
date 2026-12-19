"""Event publication + integration with existing modules."""

from __future__ import annotations

from evidence_utils import (
    close,
    make_evidence_engine,
    market_evidence,
    quote_claim,
    ts,
)

from omar_evidence import RelationshipType, VerificationStatus


def test_all_mission_event_topics_emitted(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    seen: list[str] = []
    for topic in (
        "evidence.recorded", "evidence.updated", "evidence.revised",
        "evidence.invalidated", "claim.created", "claim.assessed",
        "claim.status_changed", "claim.disputed", "claim.verified",
        "conflict.detected", "conflict.explained", "conflict.resolved",
        "source.reliability_updated", "evidence.graph_updated",
    ):
        engine.events.subscribe(
            topic, lambda e, t=topic: seen.append(t))

    # 1) evidence.recorded
    rec, _ = mod.record_evidence(
        evidence_type="market_observation", source_id="aggregator",
        payload={"close": "100", "ts": "2026-12-17T21:00:00+00:00"},
        acquired_at=ts(-60), published_at=ts(-60),
        instrument_id="equity:NASDAQ:AAPL",
        subject="equity:NASDAQ:AAPL", metric="close", value="100",
        period="2026-12-17")
    # 2) evidence.revised + graph_updated
    mod.evidence.revise(rec.evidence_id,
                        payload={"close": "101",
                                 "ts": "2026-12-17T21:00:00+00:00"},
                        change_summary="tick")
    # 3) evidence.invalidated
    mod.evidence.invalidate(rec.evidence_id, reason="bad tick")
    # 4) claim.created
    claim = quote_claim(mod)
    # 5-8) verification events (assessed/status_changed/verified path)
    # give it authoritative support → VERIFIED
    mod.record_evidence(
        evidence_type="regulatory_filing", source_id="sec_edgar",
        payload={"filing_id": "a-1", "issuer": "equity:NASDAQ:AAPL",
                 "period": "2026-12-17", "metric": "close",
                 "value": "100.00", "subject": "equity:NASDAQ:AAPL"},
        acquired_at=ts(-30), published_at=ts(-30),
        instrument_id="equity:NASDAQ:AAPL", currency="USD",
        subject="equity:NASDAQ:AAPL", metric="close",
        value="100.00", period="2026-12-17",
        reporting_period="2026-12-17")
    assessment = mod.verify_claim(claim, as_of=ts(0))
    # 9) evidence.updated (claim backlink on fresh evidence)
    mod.evidence.attach_claim(rec.evidence_id, claim.claim_id)
    # 10-12) conflict events
    b = market_evidence(mod, source_id="wire_b", close="92.00")[0]
    conf = mod.conflicts.detect_for_evidence(b)[0]
    mod.resolver.transition(conf.conflict_id, "under_review")
    mod.resolver.apply_documented_rule(
        conf.conflict_id, "revision-supersedes-v1")
    mod.resolver.resolve(conf.conflict_id,
                         explanation="wire corrected",
                         evidence_ids=[b.evidence_id])
    # 13) source.reliability_updated
    mod.reliability.record_verification_outcome("wire_b", agreed=True)
    # 14) graph_updated already via verifier links; add explicit link
    mod.graph.link(rec.evidence_id, "source:aggregator",
                   RelationshipType.REFERENCES)

    assert "evidence.recorded" in seen
    assert "evidence.revised" in seen
    assert "evidence.invalidated" in seen
    assert "claim.created" in seen
    assert "claim.assessed" in seen
    assert "claim.verified" in seen
    assert "conflict.detected" in seen
    assert "conflict.explained" in seen
    assert "conflict.resolved" in seen
    assert "evidence.graph_updated" in seen
    assert "evidence.updated" in seen
    # claim.status_changed fires when status differs from UNVERIFIED
    assert assessment.status is VerificationStatus.VERIFIED
    assert "claim.status_changed" in seen
    # source.reliability event
    assert "source.reliability_updated" in seen
    # claim.disputed only on dispute — verify separately below
    assert "claim.disputed" not in seen
    _ = None


def test_claim_disputed_event(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    seen: list[str] = []
    engine.events.subscribe("claim.disputed",
                            lambda e: seen.append(e.topic))
    # support + contradiction → DISPUTED
    mod.record_evidence(
        evidence_type="regulatory_filing", source_id="sec_edgar",
        payload={"filing_id": "a-1", "issuer": "equity:NASDAQ:AAPL",
                 "period": "2026-12-17", "metric": "close",
                 "value": "100.00", "subject": "equity:NASDAQ:AAPL"},
        acquired_at=ts(-30), published_at=ts(-30),
        instrument_id="equity:NASDAQ:AAPL", currency="USD",
        subject="equity:NASDAQ:AAPL", metric="close",
        value="100.00", period="2026-12-17",
        reporting_period="2026-12-17")
    market_evidence(mod, source_id="wire_a", close="88.00")
    claim = quote_claim(mod)
    assessment = mod.verify_claim(claim, as_of=ts(0))
    assert assessment.status is VerificationStatus.DISPUTED
    assert seen == ["claim.disputed"]


def test_events_carry_payload_metadata(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    events: dict[str, dict] = {}

    def capture(topic):
        def handler(e):
            events.setdefault(topic, dict(e.payload))
        engine.events.subscribe(topic, handler)

    for t in ("evidence.recorded", "claim.created", "claim.assessed",
              "evidence.graph_updated"):
        capture(t)
    market_evidence(mod, close="100.00")
    claim = quote_claim(mod)
    mod.verify_claim(claim, as_of=ts(0))
    assert events["evidence.recorded"]["evidence_type"] \
        == "market_observation"
    assert events["evidence.recorded"]["origin"] == "original"
    assert events["claim.created"]["category"] == "market_data"
    assert events["claim.assessed"]["assessment_id"]
    assert events["evidence.graph_updated"]["rel_type"] == "supports"


def test_broken_subscriber_does_not_break_pipeline(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)

    def bad_handler(event):
        raise RuntimeError("subscriber exploded")

    engine.events.subscribe("evidence.recorded", bad_handler)
    rec, written = mod.record_evidence(
        evidence_type="news_metadata", source_id="wire_a",
        payload={"headline": "ok"},
        acquired_at=ts(0), published_at=ts(0))
    assert written is True
    assert mod.evidence.get(rec.evidence_id) is not None
    # event failure isolation counter may tick, data intact
    assert mod.health().status.value == "OK"


def test_integration_with_acquisition_module(tmp_path):
    """Evidence can reference records acquired by Phase 1.4."""
    engine, mod, data_mod = make_evidence_engine(
        tmp_path, with_acquire=True)
    try:
        from omar_acquire import AcquisitionRequest
        from omar_acquire.types import DataCategory

        acq = engine.get_service("acquisition.engine")
        instruments = engine.get_service("acquisition.instruments")
        inst = instruments.resolve("AAPL", exchange="NASDAQ")
        report = acq.run([AcquisitionRequest(
            category=DataCategory.MARKET_DATA, instrument=inst,
            provider_id="mock", force=True)])
        outcome = report.outcomes[0]
        assert outcome.status.value == "COMPLETED"
        bar = outcome.records[0]
        # build evidence FROM the acquired record (traceable link)
        rec, written = mod.record_evidence(
            evidence_type="market_observation",
            source_id="acquisition:mock",
            payload={"close": str(bar.get("close")),
                     "ts": str(bar.get("ts"))},
            acquired_at=bar.get("ts") or ts(0),
            published_at=bar.get("ts") or ts(0),
            instrument_id=inst.instrument_id,
            provider_id="mock",
            acquisition_ref=f"{outcome.provider_id}:"
                            f"{inst.instrument_id}:"
                            f"{bar.get('ts')}",
            subject=inst.instrument_id,
            metric="close", value=str(bar.get("close")),
            period=str(bar.get("ts"))[:10],
            currency="USD",
        )
        assert written is True
        assert rec.acquisition_ref
        assert rec.origin == "original"
        # provenance via acquisition remains intact
        assert outcome.provenance
    finally:
        close(engine)


def test_events_after_persistence_ordering(tmp_path):
    """Every mission event fires only once its row exists."""
    engine, mod, _ = make_evidence_engine(tmp_path)
    problems: list[str] = []

    def check_evidence(event):
        if mod.evidence.try_get(event.get("evidence_id")) is None:
            problems.append(f"evidence.recorded:{event.get('evidence_id')}")

    def check_claim(event):
        if mod.claims.try_get(event.get("claim_id")) is None:
            problems.append(f"claim.created:{event.get('claim_id')}")

    def check_assessed(event):
        store = mod.verifier._store
        if store.get_assessment(event.get("assessment_id")) is None:
            problems.append("claim.assessed before persistence")

    def check_graph(event):
        if mod.graph._store.get_edge(event.get("edge_id")) is None:
            problems.append("graph edge event before persistence")

    engine.events.subscribe("evidence.recorded", check_evidence)
    engine.events.subscribe("claim.created", check_claim)
    engine.events.subscribe("claim.assessed", check_assessed)
    engine.events.subscribe("evidence.graph_updated", check_graph)

    market_evidence(mod, close="100.00")
    claim = quote_claim(mod)
    mod.verify_claim(claim, as_of=ts(0))
    assert problems == []
