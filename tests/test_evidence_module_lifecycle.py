"""CoreEngine integration: services, lifecycle, health, events."""

from __future__ import annotations

from omar_core import HealthStatus

from omar_evidence import (
    ClaimRegistry,
    ClaimVerifier,
    ConflictDetector,
    ConflictResolver,
    ConfidenceAssessmentService,
    EvidenceAuditService,
    EvidenceGraph,
    EvidenceMonitor,
    EvidencePolicyRegistry,
    EvidenceRegistry,
    EvidenceStore,
    EvidenceTruthModule,
    SourceDependencyService,
    SourceRegistry,
    SourceReliabilityService,
    TemporalEvidenceService,
)

from evidence_utils import close, make_evidence_engine

EXPECTED_SERVICES = {
    "evidence.registry": EvidenceRegistry,
    "evidence.repository": EvidenceStore,
    "claims.registry": ClaimRegistry,
    "claims.verifier": ClaimVerifier,
    "sources.registry": SourceRegistry,
    "sources.reliability": SourceReliabilityService,
    "sources.dependencies": SourceDependencyService,
    "conflicts.detector": ConflictDetector,
    "conflicts.resolver": ConflictResolver,
    "evidence.graph": EvidenceGraph,
    "evidence.temporal": TemporalEvidenceService,
    "evidence.confidence": ConfidenceAssessmentService,
    "evidence.policy": EvidencePolicyRegistry,
    "evidence.audit": EvidenceAuditService,
    "evidence.monitor": EvidenceMonitor,
}


def test_all_services_registered(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        for name, iface in EXPECTED_SERVICES.items():
            svc = engine.get_service(name)
            assert isinstance(svc, iface), name
        assert mod.health().status is HealthStatus.OK
    finally:
        close(engine)


def test_metadata_and_capabilities():
    md = EvidenceTruthModule.metadata
    assert md.id == "evidence.truth"
    assert md.version == "1.5.0"
    assert any("data.infrastructure" == d.name for d in md.dependencies)
    assert "claims.verify:run" in md.capabilities
    md.validate("1.0.0")


def test_health_and_status_report(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        health = mod.health()
        assert health.status is HealthStatus.OK
        assert health.details["evidence_records"] == 0
        assert health.details["ai_available"] is False
        assert health.details["audit_available"] is True
        report = mod.status_report()
        assert report["module"] == "evidence.truth"
        assert report["counts"]["evidence_records"] == 0
        assert report["claims_by_status"] == {}
        assert report["policies"]["verification"] == "1.0"
    finally:
        close(engine)


def test_hooks_emit_lifecycle_events(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path, start=False)
    events: list[str] = []
    engine.events.subscribe(
        "evidence.module.*", lambda e: events.append(e.topic))
    try:
        engine.start()
        mod.suspend("maintenance")
        mod.resume()
        engine.stop()
        assert events == [
            "evidence.module.activated",
            "evidence.module.suspended",
            "evidence.module.resumed",
            "evidence.module.stopped",
        ]
    finally:
        close(engine)


def test_failed_without_data_module(tmp_path):
    engine, mod, _ = make_evidence_engine(
        tmp_path, with_data=False, seed_sources=False, start=False)
    try:
        try:
            engine.start()
            # dependency is required → start must fail
            raise AssertionError("expected start failure")
        except Exception as exc:
            assert "data.infrastructure" in str(exc) or \
                "evidence" in str(exc).lower()
        health = mod.health()
        assert health.status is HealthStatus.FAILED
    finally:
        close(engine)


def test_restart_reentrant(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.record_evidence(
            evidence_type="market_observation",
            source_id="ecb",
            payload={"close": "10"},
            acquired_at="2026-12-18T10:00:00+00:00",
            fingerprint="b" * 64,
        )
        engine.stop()
        engine.start()
        assert mod.health().status is HealthStatus.OK
        assert mod.health().details["evidence_records"] == 1
        # re-activate re-emits seed event
        mod.activate()
    finally:
        close(engine)


def test_convenience_api_end_to_end(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, written = mod.record_evidence(
            evidence_type="economic_indicator",
            source_id="ecb",
            payload={"indicator": "inflation", "region": "EA",
                     "period": "2026-11", "value": "2.4"},
            acquired_at="2026-12-18T10:00:00+00:00",
            published_at="2026-12-18T09:00:00+00:00",
            subject="inflation:EA",
            metric="inflation",
            value="2.4",
            period="2026-11",
        )
        assert written is True
        snap = mod.monitor.snapshot()
        assert snap["counters"]["evidence_recorded"] == 1
        assert snap["counters"]["origin.original"] == 1
    finally:
        close(engine)
