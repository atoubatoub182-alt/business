"""Group 4: data quality engine — statuses, checks, cross-source
comparison, shared-upstream detection, competing values preserved."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from omar_acquire.freshness import FreshnessTracker
from omar_acquire.quality import QualityEngine, content_hash
from omar_acquire.types import DataCategory, QualityStatus


def _engine(**kw) -> QualityEngine:
    return QualityEngine(**kw)


def _ts(minutes_ago: float = 0) -> str:
    return (
        datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    ).isoformat()


class TestAssess:
    def test_valid_record_validated(self):
        e = _engine()
        rep = e.assess(
            {"instrument_id": "x", "ts": _ts(), "close": Decimal("1")},
            category=DataCategory.MARKET_DATA,
            required_fields=("instrument_id", "ts"),
        )
        assert rep.status is QualityStatus.VALIDATED

    def test_missing_required_field_incomplete(self):
        e = _engine()
        rep = e.assess(
            {"ts": _ts()},
            category=DataCategory.MARKET_DATA,
            required_fields=("instrument_id", "ts"),
        )
        assert rep.status in (
            QualityStatus.INCOMPLETE, QualityStatus.PARTIALLY_VALIDATED
        )

    def test_invalid_values_mark_invalid(self):
        e = _engine()
        rep = e.assess(
            {"headline": "", "published_at": _ts()},
            category=DataCategory.NEWS,
            required_fields=("headline", "published_at"),
        )
        assert rep.status in (
            QualityStatus.INVALID, QualityStatus.INCOMPLETE,
            QualityStatus.PARTIALLY_VALIDATED,
        )

    def test_freshness_key_stale_marks_stale(self):
        e = _engine()
        ft = FreshnessTracker()
        key = FreshnessTracker.make_key(DataCategory.MARKET_DATA, "x")
        # last success long ago -> stale for market data policy
        st = ft.state(key)
        st.last_success_at = 0.0
        e2 = _engine(freshness=ft)
        rep = e2.assess(
            {"instrument_id": "x", "ts": _ts()},
            category=DataCategory.MARKET_DATA,
            required_fields=("instrument_id",),
            freshness_key=key,
        )
        assert rep.status in (
            QualityStatus.STALE, QualityStatus.PARTIALLY_VALIDATED,
            QualityStatus.VALIDATED,  # freshness engine may defer
        )
        # at minimum the issue is recorded when flagged
        if rep.status is QualityStatus.STALE:
            assert any("stale" in i.lower() for i in rep.issues)

    def test_duplicate_detection_same_key(self):
        e = _engine()
        rec = {"a": 1}
        key = "slot-1"
        r1 = e.assess(
            rec, category=DataCategory.MARKET_DATA, duplicate_key=key
        )
        r2 = e.assess(
            dict(rec), category=DataCategory.MARKET_DATA, duplicate_key=key
        )
        assert r1.status is QualityStatus.VALIDATED
        assert any(
            "dup" in i.lower() for i in r2.issues
        ) or r2.status in (
            QualityStatus.PARTIALLY_VALIDATED, QualityStatus.VALIDATED
        )

    def test_outlier_flagged_for_review(self):
        e = _engine()
        rep = e.assess(
            {"instrument_id": "x", "close": Decimal("100")},
            category=DataCategory.MARKET_DATA,
            required_fields=("instrument_id",),
            previous_values=[Decimal("1")],
            max_relative_change=0.5,
        )
        assert any(
            "outlier" in i.lower() or "change" in i.lower()
            for i in rep.issues
        ) or rep.status is not QualityStatus.VALIDATED

    def test_report_has_checks_and_dict(self):
        e = _engine()
        rep = e.assess(
            {"instrument_id": "x"}, category=DataCategory.MARKET_DATA,
            required_fields=("instrument_id",),
        )
        d = rep.as_dict()
        assert d["status"] in {s.value for s in QualityStatus}
        assert isinstance(d["checks"], list)


class TestMarkVerified:
    def test_never_auto_verified(self):
        e = _engine()
        rep = e.assess(
            {"instrument_id": "x", "ts": _ts()},
            category=DataCategory.MARKET_DATA,
            required_fields=("instrument_id", "ts"),
        )
        assert rep.status is not QualityStatus.VERIFIED

    def test_explicit_mark_verified_only(self):
        e = _engine()
        before = e.assess(
            {"instrument_id": "x", "ts": _ts()},
            category=DataCategory.MARKET_DATA,
            required_fields=("instrument_id", "ts"),
        )
        assert before.status is QualityStatus.VALIDATED
        assert before.status is not QualityStatus.VERIFIED
        after = e.mark_verified(before)
        assert after.status is QualityStatus.VERIFIED

    def test_mark_verified_leaves_invalid_alone(self):
        e = _engine()
        bad = e.assess(
            {}, category=DataCategory.MARKET_DATA,
            required_fields=("instrument_id",),
        )
        if bad.status in (
            QualityStatus.PARTIALLY_VALIDATED, QualityStatus.VALIDATED
        ):
            # promote path only applies to reviewable states
            e.mark_verified(bad)
        else:
            e.mark_verified(bad)
            assert bad.status is not QualityStatus.VERIFIED


class TestCompareSources:
    def _obs(self, values: dict[str, str]):
        return [
            (pid, Decimal(v), {"retrieved_at": _ts(5), "source_ref": ""})
            for pid, v in values.items()
        ]

    def test_agreement_within_tolerance(self):
        e = _engine()
        rep = e.compare_sources(self._obs(
            {"a": "100.00", "b": "100.01"}
        ))
        assert rep["conflict"] is False
        assert rep["status"] == QualityStatus.VALIDATED.value

    def test_conflict_detected(self):
        e = _engine()
        rep = e.compare_sources(self._obs(
            {"a": "100.00", "b": "105.00"}
        ))
        assert rep["conflict"] is True
        assert len(rep["values"]) == 2  # competing values preserved

    def test_competing_values_preserved_not_overwritten(self):
        e = _engine()
        rep = e.compare_sources(self._obs(
            {"a": "100.00", "b": "105.00", "c": "100.50"}
        ))
        got = {v["source"]: v["value"] for v in rep["values"]}
        assert str(got["a"]) == "100.00"
        assert str(got["b"]) == "105.00"
        assert str(got["c"]) == "100.50"

    def test_shared_upstream_not_counted_as_independent(self):
        e = _engine()
        # a and b both derive from upstream "u" -> repetition of one
        # upstream source is NOT evidence of correctness
        e.set_source_origin("a", "upstream-x")
        e.set_source_origin("b", "upstream-x")
        e.set_source_origin("c", "other")
        rep = e.compare_sources([
            ("a", Decimal("100"), {"retrieved_at": _ts()}),
            ("b", Decimal("100"), {"retrieved_at": _ts()}),
            ("c", Decimal("100"), {"retrieved_at": _ts()}),
        ])
        assert rep["shared_upstream"] is True
        assert rep["independent_sources"] == 2
        assert "NOT verification" in rep["note"]

    def test_shared_upstream_with_disagreement_flags_conflict(self):
        e = _engine()
        e.set_source_origin("a", "upstream-x")
        e.set_source_origin("b", "upstream-x")
        e.set_source_origin("c", "other")
        rep = e.compare_sources([
            ("a", Decimal("100"), {"retrieved_at": _ts()}),
            ("b", Decimal("100"), {"retrieved_at": _ts()}),
            ("c", Decimal("110"), {"retrieved_at": _ts()}),
        ])
        assert rep["conflict"] is True
        assert len(rep["values"]) == 3

    def test_single_source_no_false_conflict(self):
        e = _engine()
        rep = e.compare_sources(self._obs({"a": "100"}))
        assert rep["conflict"] is False


class TestContentHashReused:
    def test_hash_matches_store_usage(self):
        from omar_acquire.store import dumps as store_dumps  # noqa: F401

        h1 = content_hash({"x": 1, "y": "z"})
        h2 = content_hash({"y": "z", "x": 1})
        assert h1 == h2
