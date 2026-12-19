"""EvidenceRegistry: record/revise/invalidate/idempotency/integrity."""

from __future__ import annotations

import pytest

from evidence_utils import close, make_evidence_engine

from omar_evidence import (
    EvidenceNotFoundError,
    EvidenceType,
    IntegrityStatus,
)


def test_record_idempotent_for_identical_content(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        kwargs = dict(
            evidence_type=EvidenceType.NEWS_METADATA,
            source_id="wire_a",
            payload={"headline": "X reports earnings", "url":
                     "https://example.com/a"},
            acquired_at="2026-12-18T10:00:00+00:00",
            published_at="2026-12-18T09:00:00+00:00",
        )
        first, written1 = mod.record_evidence(**kwargs)
        second, written2 = mod.record_evidence(**kwargs)
        assert written1 is True
        assert written2 is False  # identical → no duplicate
        assert first.evidence_id == second.evidence_id
        assert mod.evidence.count() == 1
    finally:
        close(engine)


def test_record_distinct_content_distinct_rows(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        a, _ = mod.record_evidence(
            evidence_type=EvidenceType.NEWS_METADATA,
            source_id="wire_a",
            payload={"headline": "One"},
            acquired_at="2026-12-18T10:00:00+00:00")
        b, _ = mod.record_evidence(
            evidence_type=EvidenceType.NEWS_METADATA,
            source_id="wire_a",
            payload={"headline": "Two"},
            acquired_at="2026-12-18T10:00:00+00:00")
        assert a.evidence_id != b.evidence_id
        assert mod.evidence.count() == 2
    finally:
        close(engine)


def test_oversized_payload_rejected(tmp_path):
    from omar_evidence import EvidenceTooLargeError

    engine, mod, _ = make_evidence_engine(
        tmp_path, module_cfg={"policy": {"evidence": {
            "max_payload_bytes": 512}}})
    try:
        with pytest.raises(EvidenceTooLargeError):
            mod.record_evidence(
                evidence_type=EvidenceType.NEWS_METADATA,
                source_id="wire_a",
                payload={"blob": "x" * 4096},
                acquired_at="2026-12-18T10:00:00+00:00")
    finally:
        close(engine)


def test_revise_creates_new_version_keeps_history(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = mod.record_evidence(
            evidence_type=EvidenceType.ECONOMIC_INDICATOR,
            source_id="ecb",
            payload={"indicator": "gdp", "region": "EA",
                     "period": "2026-Q3", "value": "0.4"},
            acquired_at="2026-12-18T10:00:00+00:00",
            subject="gdp:EA", metric="gdp", value="0.4",
            period="2026-Q3")
        revised = mod.evidence.revise(
            rec.evidence_id,
            payload={"indicator": "gdp", "region": "EA",
                     "period": "2026-Q3", "value": "0.5"},
            change_summary="official revision 0.4 → 0.5")
        assert revised.version == 2
        # old value preserved in revisions table
        revs = mod.evidence.revisions(rec.evidence_id)
        assert len(revs) >= 2
        assert revs[0]["snapshot"]["payload"]["value"] == "0.4"
        assert revs[-1]["snapshot"]["payload"]["value"] == "0.5"
        # current row carries new value; original never destroyed
        assert mod.evidence.get(rec.evidence_id).payload["value"] == "0.5"
    finally:
        close(engine)


def test_invalidate_preserves_row(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = mod.record_evidence(
            evidence_type=EvidenceType.NEWS_METADATA,
            source_id="wire_a",
            payload={"headline": "suspect"},
            acquired_at="2026-12-18T10:00:00+00:00")
        updated = mod.evidence.invalidate(rec.evidence_id,
                                          reason="retracted by publisher")
        assert updated.integrity_status is IntegrityStatus.MISMATCH
        # row still readable — never deleted
        assert mod.evidence.get(rec.evidence_id) is not None
        with pytest.raises(EvidenceNotFoundError):
            mod.evidence.invalidate("ghost", reason="x")
    finally:
        close(engine)


def test_verify_integrity_detects_tamper(tmp_path):
    from omar_evidence.store import SCHEMAS

    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = mod.record_evidence(
            evidence_type=EvidenceType.FINANCIAL_STATEMENT,
            source_id="sec_edgar",
            payload={"value": "10"},
            acquired_at="2026-12-18T10:00:00+00:00")
        ok = mod.evidence.verify_integrity(rec.evidence_id)
        assert ok["ok"] is True and ok["status"] == "valid"
        # tamper payload, keep old hash
        mod.verifier._store._repo(SCHEMAS[0]).update(
            rec.evidence_id, {"payload": '{"value": "11"}'})
        bad = mod.evidence.verify_integrity(rec.evidence_id)
        assert bad["ok"] is False and bad["status"] == "mismatch"
        # status change is recorded + auditable via revisions
        rec2 = mod.evidence.get(rec.evidence_id)
        assert rec2.integrity_status is IntegrityStatus.MISMATCH
    finally:
        close(engine)


def test_attach_claim_backlink(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = mod.record_evidence(
            evidence_type=EvidenceType.MARKET_OBSERVATION,
            source_id="aggregator",
            payload={"close": "1", "ts": "2026-12-17T21:00:00+00:00"},
            acquired_at="2026-12-18T10:00:00+00:00")
        claim, _ = mod.claims.create(
            text="close was 1", category="market_data",
            subject="equity:NASDAQ:AAPL", predicate="close")
        mod.evidence.attach_claim(rec.evidence_id, claim.claim_id)
        got = mod.evidence.get(rec.evidence_id)
        assert claim.claim_id in got.related_claim_ids
        # idempotent
        mod.evidence.attach_claim(rec.evidence_id, claim.claim_id)
        assert mod.evidence.get(rec.evidence_id).related_claim_ids \
            .count(claim.claim_id) == 1
    finally:
        close(engine)


def test_fingerprint_duplicate_lookup(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        rec, _ = mod.record_evidence(
            evidence_type=EvidenceType.MARKET_OBSERVATION,
            source_id="aggregator",
            payload={"close": "5"},
            acquired_at="2026-12-18T10:00:00+00:00",
            subject="equity:NASDAQ:AAPL", metric="close", value="5",
            period="2026-12-17")
        hits = mod.verifier._store.find_evidence_by_fingerprint(
            rec.fingerprint)
        assert [h.evidence_id for h in hits] == [rec.evidence_id]
    finally:
        close(engine)


def test_record_rejects_non_mapping_payload(tmp_path):
    from omar_evidence import EvidenceValidationError

    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        with pytest.raises(EvidenceValidationError):
            mod.record_evidence(
                evidence_type=EvidenceType.NEWS_METADATA,
                source_id="wire_a",
                payload=["not", "a", "mapping"],
                acquired_at="2026-12-18T10:00:00+00:00")
    finally:
        close(engine)


def test_unknown_evidence_type_rejected(tmp_path):
    from omar_evidence import EvidenceValidationError

    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        with pytest.raises(EvidenceValidationError):
            mod.record_evidence(
                evidence_type="dream_journal",
                source_id="wire_a",
                payload={"x": 1},
                acquired_at="2026-12-18T10:00:00+00:00")
    finally:
        close(engine)
