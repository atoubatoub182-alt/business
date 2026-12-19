"""Source identity, reliability transparency, dependency intelligence."""

from __future__ import annotations

from evidence_utils import close, make_evidence_engine

from omar_evidence import (
    IndependenceState,
    ReliabilityDimension,
    ReliabilityKind,
    SourceNotFoundError,
    SourceValidationError,
)


def test_register_and_get(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        prof = mod.sources.register(
            "my_source", source_type="regulatory",
            organization="Org", official=True, primary=True)
        assert prof.metadata_version == 1
        again = mod.sources.register(
            "my_source", source_type="regulatory",
            organization="Org", official=True, primary=True)
        assert again.metadata_version == 1  # identical → no bump
        changed = mod.sources.register(
            "my_source", source_type="regulatory",
            organization="Org", official=False, primary=True)
        assert changed.metadata_version == 2
        assert mod.sources.get("my_source").official is False
    finally:
        close(engine)


def test_unknown_source_raises(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path, seed_sources=False)
    try:
        with __import__("pytest").raises(SourceNotFoundError):
            mod.sources.get("ghost")
        # ensure() creates a minimal unknown profile
        prof = mod.sources.ensure("ghost")
        assert prof.source_type == "unknown"
        assert prof.official is None
    finally:
        close(engine)


def test_reliability_report_components_visible(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.reliability.observe(
            "wire_a", ReliabilityDimension.AUTHENTICITY,
            value=0.9, kind=ReliabilityKind.MEASURED,
            note="domain key verified")
        mod.reliability.observe(
            "wire_a", ReliabilityDimension.AUTHORITY,
            value=0.4, kind=ReliabilityKind.ASSIGNED,
            note="editorial classification")
        report = mod.reliability.evaluate("wire_a")
        assert report.scoring_version == "1.0"
        assert report.methodology  # documented
        auth = report.dimension(ReliabilityDimension.AUTHENTICITY)
        assert auth["value"] == 0.9
        assert auth["kind"] == "measured"
        # missing dimensions stay unassessed — never imputed
        assert "timeliness" in report.unassessed
        assert report.dimensions["timeliness"]["value"] is None
        # overall withheld: only 2 of 10 assessed (< min 3)
        assert report.overall is None
        assert any("overall withheld" in n for n in report.notes)
        # third assessment unlocks overall, still exposing components
        mod.reliability.observe(
            "wire_a", ReliabilityDimension.TRACEABILITY,
            value=0.8, kind=ReliabilityKind.MEASURED)
        report2 = mod.reliability.evaluate("wire_a")
        assert report2.overall is not None
        assert report2.assessed_count == 3
        d = report2.as_dict()
        assert d["dimensions"]["authority"]["kind"] == "assigned"
        assert len(report2.unassessed) == 7
    finally:
        close(engine)


def test_reliability_rejects_bad_inputs(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        with __import__("pytest").raises(SourceValidationError):
            mod.reliability.observe(
                "wire_a", "vibes", value=0.5)
        with __import__("pytest").raises(SourceValidationError):
            mod.reliability.observe(
                "wire_a", ReliabilityDimension.AUTHORITY, value=1.5)
        with __import__("pytest").raises(SourceValidationError):
            mod.reliability.observe(
                "wire_a", ReliabilityDimension.AUTHORITY,
                value=0.5, kind="vibes")
    finally:
        close(engine)


def test_measured_history_moves_with_outcomes(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.reliability.record_verification_outcome("wire_a", agreed=True)
        mod.reliability.record_verification_outcome("wire_a", agreed=True)
        mod.reliability.record_verification_outcome("wire_a", agreed=False)
        rows = mod.reliability.history(
            "wire_a", ReliabilityDimension.HISTORICAL_ACCURACY)
        assert len(rows) == 3
        last = float(rows[-1]["value"])
        assert abs(last - (2 / 3)) < 0.01  # rounded, no false precision
    finally:
        close(engine)


def test_shared_upstream_detected(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.sources.register("site_a", source_type="aggregator")
        mod.sources.register("site_b", source_type="aggregator")
        mod.sources.register("site_c", source_type="aggregator")
        mod.dependencies.declare("site_a", "original_wire",
                                 basis="reprint")
        mod.dependencies.declare("site_b", "original_wire",
                                 basis="reprint")
        result = mod.dependencies.shared_upstream("site_a", "site_b")
        assert result["state"] == IndependenceState.SHARED_UPSTREAM.value
        assert "original_wire" in result["shared"]
    finally:
        close(engine)


def test_independence_unknown_not_inferred(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path, seed_sources=False)
    try:
        mod.sources.register("x1")
        mod.sources.register("x2")
        result = mod.dependencies.shared_upstream("x1", "x2")
        assert result["state"] == IndependenceState.UNKNOWN.value
        pair = mod.dependencies.assess_pair("x1", "x2")
        assert pair["state"] == IndependenceState.UNKNOWN.value
        # conservative corroboration count: unknown ≠ independent
        group = mod.dependencies.assess_group(["x1", "x2"])
        assert group["independent_pairs"] == 0
        assert group["unknown_pairs"] == 1
        value, note = mod.dependencies.independence_value(["x1", "x2"])
        assert value is None
        assert "not established" in note
    finally:
        close(engine)


def test_positive_independence_declaration(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.dependencies.declare_independent(
            "wire_a", "ecb", basis="disjoint desks, different countries")
        pair = mod.dependencies.assess_pair("wire_a", "ecb")
        assert pair["state"] == IndependenceState.INDEPENDENT.value
        value, note = mod.dependencies.independence_value(["wire_a", "ecb"])
        assert value == 1.0
        assert "1/1" in note
        # basis is mandatory
        try:
            mod.dependencies.declare_independent("wire_a", "aggregator",
                                                 basis="")
            raise AssertionError("basis required")
        except SourceValidationError:
            pass
    finally:
        close(engine)


def test_self_upstream_rejected(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        try:
            mod.dependencies.declare("wire_a", "wire_a")
            raise AssertionError("self upstream rejected")
        except SourceValidationError:
            pass
    finally:
        close(engine)


def test_upstream_walk_cycle_safe(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path, seed_sources=False)
    try:
        for s in ("n1", "n2", "n3"):
            mod.sources.register(s)
        mod.dependencies.declare("n1", "n2")
        mod.dependencies.declare("n2", "n3")
        mod.dependencies.declare("n3", "n1")  # cycle in declared data
        walk = mod.dependencies.upstream("n1")
        assert walk["cycle_free"] is True
        assert set(walk["upstream"]) == {"n2", "n3"}
        assert len(walk["upstream"]) == 2  # no infinite loop
    finally:
        close(engine)


def test_reliability_uses_latest_measured(tmp_path):
    engine, mod, _ = make_evidence_engine(tmp_path)
    try:
        mod.reliability.observe("ecb", ReliabilityDimension.TIMELINESS,
                                value=0.5, kind=ReliabilityKind.MEASURED)
        mod.reliability.observe("ecb", ReliabilityDimension.TIMELINESS,
                                value=0.95, kind=ReliabilityKind.MEASURED)
        report = mod.reliability.evaluate("ecb")
        assert report.dimension(ReliabilityDimension.TIMELINESS)["value"] \
            == 0.95
        # assigned never overrides measured
        mod.reliability.observe("ecb", ReliabilityDimension.TIMELINESS,
                                value=0.1, kind=ReliabilityKind.ASSIGNED)
        report2 = mod.reliability.evaluate("ecb")
        assert report2.dimension(ReliabilityDimension.TIMELINESS)["value"] \
            == 0.95
    finally:
        close(engine)
