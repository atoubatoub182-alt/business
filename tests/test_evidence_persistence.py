"""Persistence: schemas, idempotency, restart, pagination, audit."""

from __future__ import annotations

from evidence_utils import (
    close,
    make_evidence_engine,
    market_evidence,
    quote_claim,
    ts,
)

from omar_evidence import SCHEMAS, EvidenceStore


def test_all_schemas_created(tmp_path):
    engine, mod, data_mod = make_evidence_engine(tmp_path)
    try:
        names = {s.name for s in SCHEMAS}
        assert len(names) == 12
        counts = mod.health().details
        assert "evidence_records" in counts
        # tables exist in the shared database
        store = mod.verifier._store
        assert store.counts().keys() >= {
            "evidence_records", "evidence_claims", "evidence_edges",
            "evidence_assessments", "evidence_conflicts",
            "evidence_policies"}
        # policies persisted at startup
        policies = store.list_policies()
        kinds = {p["kind"] for p in policies}
        assert kinds == {"confidence", "verification", "evidence"}
    finally:
        close(engine)


def test_restart_preserves_everything(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = mod.record_evidence(
            evidence_type="market_observation",
            source_id="aggregator",
            payload={"close": "100", "ts": "2026-12-17T21:00:00+00:00"},
            acquired_at=ts(-60), published_at=ts(-60),
            instrument_id="equity:NASDAQ:AAPL",
            subject="equity:NASDAQ:AAPL", metric="close",
            value="100", period="2026-12-17")
        claim = quote_claim(mod)
        assessment = mod.verify_claim(claim, as_of=ts(0))
        mod.graph.link(rec.evidence_id, claim.claim_id, "supports")
        engine.stop()

        # fresh engine on the same files
        engine2, mod2, _ = make_evidence_engine(tmp_path)
        try:
            assert mod2.evidence.get(rec.evidence_id).payload \
                == {"close": "100",
                    "ts": "2026-12-17T21:00:00+00:00"}
            stored_claim = mod2.claims.get(claim.claim_id)
            assert stored_claim.verification_status.value == \
                assessment.status.value
            assert mod2.verifier._store.latest_assessment(
                claim.claim_id).assessment_id == assessment.assessment_id
            assert mod2.graph.count() >= 1
            # sources survived too
            assert "aggregator" in mod2.sources.ids()
        finally:
            close(engine2)
    finally:
        close(engine)


def test_evidence_upsert_idempotent_across_calls(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        kwargs = dict(
            evidence_type="news_metadata", source_id="wire_a",
            payload={"headline": "Same story"},
            acquired_at=ts(0), published_at=ts(0))
        a, w1 = mod.record_evidence(**kwargs)
        b, w2 = mod.record_evidence(**kwargs)
        c, w3 = mod.record_evidence(**{**kwargs,
                                       "payload": {"headline": "New"}})
        assert (w1, w2, w3) == (True, False, True)
        assert a.evidence_id == b.evidence_id
        assert c.evidence_id != a.evidence_id
        assert mod.health().details["evidence_records"] == 2
    finally:
        close(engine)


def test_assessment_idempotent(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, close="100.00")
        claim = quote_claim(mod)
        first = mod.verify_claim(claim, as_of=ts(0))
        store = mod.verifier._store
        assert store.put_assessment(first) is False  # same id → no dup
        assert len(store.assessments_for(claim.claim_id)) == 1
        # different as_of → different assessment id → new row
        second = mod.verify_claim(claim, as_of=ts(60 * 24))
        assert second.assessment_id != first.assessment_id
        assert len(store.assessments_for(claim.claim_id)) == 2
        # latest first (sorted desc)
        latest = store.latest_assessment(claim.claim_id)
        assert latest.assessment_id == second.assessment_id
    finally:
        close(engine)


def test_queries_bounded(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        # store caps pages at 500
        rows = mod.verifier._store.query_evidence(limit=10_000)
        assert len(rows) <= 500
        claims = mod.verifier._store.list_claims(limit=10_000)
        assert len(claims) <= 500
        # invalid limit raises (repository page limits)
        from omar_data.errors import DataError
        try:
            mod.verifier._store._repo(SCHEMAS[0]).list(limit=99999)
            raise AssertionError("expected DataError")
        except DataError:
            pass
    finally:
        close(engine)


def test_audit_via_provenance(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        audit = mod.health().details["audit_available"]
        assert audit is True
        from omar_evidence import EvidenceAuditService
        svc = engine.get_service("evidence.audit")
        assert isinstance(svc, EvidenceAuditService)
        svc.record("claim.assessed", entity_type="claim",
                   entity_id="clm-1",
                   details={"status": "supported",
                            "note": "bearer abcdefghijklmnop123456"},
                   correlation_id="corr-1")
        events = svc.events(action="claim.assessed")
        assert events
        assert events[-1].correlation_id == "corr-1"
        # secrets redacted in details
        assert "abcdefghijklmnop123456" not in str(
            events[-1].details)
        # missing backend → honest no-op
        bare = EvidenceAuditService(None)
        assert bare.available is False
        assert bare.record("x") is None
        assert bare.events() == []
        try:
            bare.require()
            raise AssertionError("expected EvidenceDependencyError")
        except Exception as exc:
            assert "unavailable" in str(exc)
    finally:
        close(engine)


def test_revisions_append_only(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = mod.record_evidence(
            evidence_type="economic_indicator", source_id="ecb",
            payload={"indicator": "cpi", "region": "EA",
                     "period": "2026-10", "value": "2.4"},
            acquired_at=ts(-100), subject="cpi:EA",
            metric="cpi", value="2.4", period="2026-10")
        mod.evidence.revise(rec.evidence_id,
                            payload={"indicator": "cpi", "region": "EA",
                                     "period": "2026-10", "value": "2.5"},
                            change_summary="revision")
        revs = mod.evidence.revisions(rec.evidence_id)
        # first row (created) still present after revision
        assert revs[0]["change_summary"] == "created"
        assert revs[0]["snapshot"]["payload"]["value"] == "2.4"
        assert any(r["snapshot"]["payload"].get("value") == "2.5"
                   for r in revs)
        versions = [r["version"] for r in revs]
        assert versions == sorted(versions)
    finally:
        close(engine)


def test_conflict_history_survives_state_changes(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="wire_a", close="100.00")
        b = market_evidence(mod, source_id="wire_b", close="92.00")[0]
        conf = mod.conflicts.detect_for_evidence(b)[0]
        mod.resolver.transition(conf.conflict_id, "under_review")
        mod.resolver.resolve(conf.conflict_id,
                             explanation="corrected wire",
                             evidence_ids=[b.evidence_id])
        again = mod.resolver.get(conf.conflict_id)
        assert len(again.history) == 2
        # original competing values intact after resolution
        assert {e["value"] for e in again.competing_evidence} == {
            "100.00", "92.00"}
    finally:
        close(engine)
