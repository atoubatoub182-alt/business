"""Conflict detection: comparability first; lifecycle preserves history."""

from __future__ import annotations

import pytest

from evidence_utils import close, make_evidence_engine, market_evidence

from omar_evidence import (
    ConflictCategory,
    ConflictState,
    ConflictStateError,
    EvidenceType,
)


def _record(mod, **kw):
    base = dict(
        evidence_type=EvidenceType.FINANCIAL_STATEMENT,
        source_id="wire_a",
        acquired_at="2026-12-18T10:00:00+00:00",
        published_at="2026-12-18T09:00:00+00:00",
        currency="USD",
    )
    base.update(kw)
    return mod.record_evidence(**base)[0]


def test_currency_difference_is_not_a_conflict(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        _record(mod, payload={"metric": "revenue", "value": "100",
                              "period": "FY2025", "subject": "co"},
                subject="co", metric="revenue", value="100",
                period="FY2025", reporting_period="FY2025")
        _record(mod, payload={"metric": "revenue", "value": "92",
                              "period": "FY2025", "subject": "co"},
                subject="co", metric="revenue", value="92",
                period="FY2025", reporting_period="FY2025",
                currency="EUR")
        conflicts = mod.verifier._store.list_conflicts()
        assert conflicts == []  # currency mismatch → not compared
    finally:
        close(engine)


def test_period_difference_is_not_a_conflict(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        _record(mod, payload={"metric": "revenue", "value": "100",
                              "period": "FY2025", "subject": "co",
                              "accounting_basis": "gaap"},
                subject="co", metric="revenue", value="100",
                period="FY2025", reporting_period="FY2025")
        _record(mod, payload={"metric": "revenue", "value": "80",
                              "period": "FY2024", "subject": "co",
                              "accounting_basis": "gaap"},
                subject="co", metric="revenue", value="80",
                period="FY2024", reporting_period="FY2024")
        assert mod.verifier._store.list_conflicts() == []
    finally:
        close(engine)


def test_accounting_basis_difference_is_not_a_conflict(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        _record(mod, payload={"metric": "revenue", "value": "100",
                              "period": "FY2025", "subject": "co",
                              "accounting_basis": "gaap"},
                subject="co", metric="revenue", value="100",
                period="FY2025", reporting_period="FY2025")
        _record(mod, payload={"metric": "revenue", "value": "96",
                              "period": "FY2025", "subject": "co",
                              "accounting_basis": "ifrs"},
                subject="co", metric="revenue", value="96",
                period="FY2025", reporting_period="FY2025")
        assert mod.verifier._store.list_conflicts() == []
    finally:
        close(engine)


def test_adjusted_vs_unadjusted_not_compared(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="wire_a", close="100.00",
                        adjusted=False)
        market_evidence(mod, source_id="wire_b", close="99.40",
                        adjusted=True)
        assert mod.verifier._store.list_conflicts() == []
    finally:
        close(engine)


def test_genuine_value_mismatch_opens_conflict(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        a = market_evidence(mod, source_id="wire_a",
                            close="100.00")[0]
        b = market_evidence(mod, source_id="wire_b",
                            close="92.00")[0]
        conflicts = mod.conflicts.detect_for_evidence(b)
        assert len(conflicts) == 1
        conf = conflicts[0]
        assert conf.state is ConflictState.OPEN
        assert conf.category is ConflictCategory.VALUE_MISMATCH
        assert conf.severity.value == "high"  # 8% spread
        ids = {e["evidence_id"] for e in conf.competing_evidence}
        assert {a.evidence_id, b.evidence_id} == ids
        # values preserved (competing, not overwritten)
        values = {e["value"] for e in conf.competing_evidence}
        assert values == {"100.00", "92.00"}
        # re-detection is idempotent
        again = mod.conflicts.detect_for_evidence(b)
        assert again[0].conflict_id == conf.conflict_id
        assert len(mod.verifier._store.list_conflicts()) == 1
        # event emitted
        snap = mod.monitor.snapshot()
        assert snap["counters"].get("conflicts_recorded", 0) >= 1
    finally:
        close(engine)


def test_revision_conflict_auto_explained(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        a = _record(mod, payload={"indicator": "cpi", "region": "EA",
                                  "period": "2026-10", "value": "2.4",
                                  "subject": "cpi:EA"},
                    subject="cpi:EA", metric="cpi", value="2.4",
                    period="2026-10", reporting_period="2026-10")
        b = _record(mod, payload={"indicator": "cpi", "region": "EA",
                                  "period": "2026-10", "value": "2.5",
                                  "subject": "cpi:EA", "revised": True},
                    subject="cpi:EA", metric="cpi", value="2.5",
                    period="2026-10", reporting_period="2026-10")
        conflicts = mod.conflicts.detect_for_evidence(b)
        assert conflicts
        conf = conflicts[0]
        assert conf.category is ConflictCategory.REVISION
        # documented rule applied automatically with explanation
        assert conf.state is ConflictState.EXPLAINED
        assert conf.resolution["rule"] == "revision-supersedes-v1"
        assert conf.resolution["explanation"]
        # both values still preserved
        assert len(conf.competing_evidence) == 2
        _ = a
    finally:
        close(engine)


def test_conflict_lifecycle_requires_explanation(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="wire_a", close="100.00")
        b = market_evidence(mod, source_id="wire_b", close="92.00")[0]
        conf = mod.conflicts.detect_for_evidence(b)[0]
        # OPEN → UNDER_REVIEW needs no explanation
        mod.resolver.transition(conf.conflict_id,
                                ConflictState.UNDER_REVIEW)
        # → RESOLVED requires explanation AND evidence
        with pytest.raises(ConflictStateError):
            mod.resolver.transition(conf.conflict_id,
                                    ConflictState.RESOLVED,
                                    explanation="")
        with pytest.raises(ConflictStateError):
            mod.resolver.transition(
                conf.conflict_id, ConflictState.RESOLVED,
                explanation="because")
        # SUPERSEDED is legal from UNDER_REVIEW — use an illegal edge:
        # RESOLVED → OPEN is not on the transition table
        done = mod.resolver.resolve(
            conf.conflict_id,
            explanation="wire B issued a correction notice",
            evidence_ids=[b.evidence_id])
        assert done.state is ConflictState.RESOLVED
        assert done.resolution["explanation"].startswith("wire B")
        # history preserved: every transition appended
        assert [h["to"] for h in done.history] == ["under_review",
                                                   "resolved"]
        # competing evidence untouched
        assert len(done.competing_evidence) == 2
        # illegal edge: RESOLVED → OPEN
        with pytest.raises(ConflictStateError):
            mod.resolver.transition(conf.conflict_id, ConflictState.OPEN)
    finally:
        close(engine)


def test_claim_vs_claim_conflict(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        a, _ = mod.claims.create(
            text="rev grew", category="fundamental",
            subject="co", predicate="revenue", value="100",
            currency="USD")
        b, _ = mod.claims.create(
            text="rev shrank", category="fundamental",
            subject="co", predicate="revenue", value="90",
            currency="USD")
        conf = mod.conflicts.detect_claims(a, b)
        assert conf is not None
        assert conf.category is ConflictCategory.CLAIM_CONFLICT
        assert conf.state is ConflictState.OPEN
        assert set(conf.competing_claims) == {a.claim_id, b.claim_id}
        # different subjects/predicates/periods never conflict
        c, _ = mod.claims.create(
            text="other", category="fundamental",
            subject="other-co", predicate="revenue", value="100")
        assert mod.conflicts.detect_claims(a, c) is None
        d, _ = mod.claims.create(
            text="same", category="fundamental",
            subject="co", predicate="revenue", value="100",
            currency="USD",
            period_start="2025-01-01T00:00:00+00:00")
        assert mod.conflicts.detect_claims(a, d) is None  # period differs
    finally:
        close(engine)


def test_open_conflicts_query(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="wire_a", close="100.00")
        b = market_evidence(mod, source_id="wire_b", close="92.00")[0]
        conf = mod.conflicts.detect_for_evidence(b)[0]
        assert conf.conflict_id in [
            c.conflict_id for c in mod.resolver.open_conflicts()]
        mod.resolver.resolve(
            conf.conflict_id, explanation="corrected",
            evidence_ids=[b.evidence_id])
        assert conf.conflict_id not in [
            c.conflict_id for c in mod.resolver.open_conflicts()]
    finally:
        close(engine)


def test_unknown_rule_rejected(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        market_evidence(mod, source_id="wire_a", close="100.00")
        b = market_evidence(mod, source_id="wire_b", close="92.00")[0]
        conf = mod.conflicts.detect_for_evidence(b)[0]
        with pytest.raises(ConflictStateError):
            mod.resolver.apply_documented_rule(
                conf.conflict_id, "wishful-thinking-v9")
    finally:
        close(engine)
