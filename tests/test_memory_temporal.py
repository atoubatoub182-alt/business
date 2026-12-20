"""Temporal: as-of queries, snapshots, reconstruction, no look-ahead."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import TemporalMemoryError, TemporalMode


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    # fact evolving over time: three recorded versions
    f1, _ = mod.record_fact(
        ids["apple"], "financial.pe_ratio", "25.0",
        data_type="decimal", valid_from=ts(-3000),
        evidence_refs=["ev-1"], recorded_at=ts(-2900))
    f2 = mod.revise_fact(
        f1.fact_id, value="28.0",
        evidence_refs=["ev-2"], recorded_at=ts(-1000),
        note="restated multiple")
    f3 = mod.revise_fact(
        f2.fact_id, value="30.0",
        evidence_refs=["ev-3"], recorded_at=ts(-100),
        note="new filing")
    # late-arriving fact: valid far in the past, recorded recently
    mod.record_fact(
        ids["apple"], "backdated.metric", "5",
        valid_from=ts(-5000), valid_to=ts(-4000),
        recorded_at=ts(-100))
    # relationship that ends in the FUTURE of the real clock —
    # created_at is wall-clock, so as-of queries must be anchored to
    # real time too (fixed-clock anchors rot as the wall clock moves)
    _now = datetime.now(timezone.utc)
    _rel_from = (_now - timedelta(minutes=10)).isoformat(
        timespec="seconds")
    _rel_to = (_now + timedelta(minutes=3000)).isoformat(
        timespec="seconds")
    mod.record_relationship(
        ids["wire"], ids["apple"], "SUPPLIES",
        valid_from=_rel_from, valid_to=_rel_to,
        evidence_refs=["ev-r"])
    # event + revision
    ev, _ = mod.record_event("product_announcement", "Vision Pro",
                             ts(-700), entity_ids=[ids["apple"]])
    mod.events.revise(ev.event_id, title="Vision Pro 2")
    # analysis evaluated before the latest filing
    mod.analyses.create("valuation", "pre-earnings estimate",
                        subject_ids=(ids["apple"],),
                        evaluated_at=ts(-2000))
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestAsOfFacts:
    def test_look_ahead_guard(self, env):
        """Facts recorded after the as-of instant are invisible."""
        _, mod, ids = env
        rows = mod.temporal.facts_as_of(
            ids["apple"], at=ts(-1500))
        # the -100 recorded backdated fact must not appear
        assert not any(f.predicate == "backdated.metric"
                       for f in rows)
        # every visible fact was recorded at or before the instant
        for f in rows:
            assert f.recorded_at <= ts(-1500)

    def test_as_of_includes_old_facts(self, env):
        _, mod, ids = env
        rows = mod.temporal.facts_as_of(
            ids["apple"], at=ts(-50))
        assert any(f.predicate == "financial.pe_ratio"
                   for f in rows)
        assert any(f.predicate == "backdated.metric"
                   for f in rows)

    def test_valid_time_mode_respects_window(self, env):
        _, mod, ids = env
        # backdated fact valid [-5000, -4000]: visible in valid
        # mode inside the window only if already recorded — it was
        # recorded at -100, so it is NEVER visible before -100
        before = mod.temporal.facts_as_of(
            ids["apple"], at=ts(-4500),
            mode=TemporalMode.VALID_TIME)
        assert not any(f.predicate == "backdated.metric"
                       for f in before)
        # after recording, valid mode at -4500 still excludes it
        # (window closed) — validity ≠ recorded
        after = mod.temporal.facts_as_of(
            ids["apple"], at=ts(-50),
            mode=TemporalMode.VALID_TIME)
        assert not any(f.predicate == "backdated.metric"
                       for f in after)
        # system mode at -50 includes it (row exists, recorded)
        sys_rows = mod.temporal.facts_as_of(
            ids["apple"], at=ts(-50),
            mode=TemporalMode.SYSTEM_TIME)
        assert any(f.predicate == "backdated.metric"
                   for f in sys_rows)

    def test_revision_reconstruction(self, env):
        """Belief at time T = state before the first later revision."""
        _, mod, ids = env
        fact = mod.facts.search(subject_id=ids["apple"],
                                predicate="financial.pe_ratio")[0]
        revs = mod.revisions_of("fact", fact.fact_id)
        # each revise stores the PREVIOUS state → 2 rows for 3 versions
        assert [r["version"] for r in revs] == [1, 2]
        # timeline: v1 @-2900, v2 @-1000, v3 @-100
        at_1500 = mod.fact_as_of(fact.fact_id, ts(-1500))
        assert at_1500["object_value"] == "25.0"   # before v2
        at_500 = mod.fact_as_of(fact.fact_id, ts(-500))
        assert at_500["object_value"] == "28.0"    # before v3
        at_0 = mod.fact_as_of(fact.fact_id, ts(0))
        assert at_0["object_value"] == "30.0"      # current

    def test_fact_as_of_no_lookahead(self, env):
        _, mod, ids = env
        fact = mod.facts.search(subject_id=ids["apple"],
                                predicate="backdated.metric")[0]
        # recorded at -100 → not knowable at -1500
        with pytest.raises(TemporalMemoryError):
            mod.fact_as_of(fact.fact_id, ts(-1500))
        out = mod.fact_as_of(fact.fact_id, ts(-1500),
                             allow_future=True)
        assert out is not None

    def test_current_state_when_no_history(self, env):
        _, mod, ids = env
        f, _ = mod.record_fact(ids["apple"], "x.y", "1",
                               recorded_at=ts(-10))
        revs = mod.revisions_of("fact", f.fact_id)
        # recording alone creates no revision rows — history starts
        # at the first change
        assert revs == []
        out = mod.fact_as_of(f.fact_id, ts(-5))
        assert out["object_value"] == "1"

    def test_invalid_range_rejected(self, env):
        _, mod, ids = env
        with pytest.raises(TemporalMemoryError):
            mod.temporal.changes_between(
                ids["apple"], ts(100), ts(-100))


class TestEntityAsOf:
    def test_entity_snapshot(self, env):
        _, mod, ids = env
        # entities are created on the real wall clock → the as-of view
        # must be anchored to the real clock too (fixed ts() anchors
        # rot once the wall clock passes them — the view must be a
        # time strictly after creation, which this asserts forever)
        at = (datetime.now(timezone.utc) + timedelta(minutes=5)
              ).isoformat(timespec="seconds")
        view = mod.reconstruct_as_of(ids["apple"], at)
        assert view["entity_known"] is True
        assert view["fact_count"] >= 1
        assert view["as_of"] == at

    def test_entity_created_after_as_of(self, env):
        _, mod, ids = env
        view = mod.reconstruct_as_of(ids["apple"], ts(-1500))
        assert view["entity_known"] is False

    def test_entity_not_yet_known(self, env):
        _, mod, ids = env
        view = mod.reconstruct_as_of(ids["apple"], ts(-99999))
        assert view["entity_known"] is False

    def test_no_lookahead_in_entity_view(self, env):
        _, mod, ids = env
        view = mod.reconstruct_as_of(ids["apple"], ts(-1500))
        for f in view["facts"]:
            assert f["recorded_at"] <= ts(-1500)


class TestRelationshipHistory:
    def test_relation_validity(self, env):
        _, mod, ids = env
        rel = mod.relationships.query(
            from_id=ids["wire"], to_id=ids["apple"])[0]
        now = datetime.now(timezone.utc)
        # valid mode: inside the real-clock validity window and
        # already known (created_at <= at)
        inside_at = (now + timedelta(minutes=5)).isoformat(
            timespec="seconds")
        inside = mod.temporal.relationships_as_of(
            ids["apple"], at=inside_at,
            mode=TemporalMode.VALID_TIME)
        assert any(r.rel_id == rel.rel_id for r in inside)
        # beyond valid_to → excluded from valid-time view
        after_at = (now + timedelta(minutes=6000)).isoformat(
            timespec="seconds")
        after = mod.temporal.relationships_as_of(
            ids["apple"], at=after_at,
            mode=TemporalMode.VALID_TIME)
        assert all(r.rel_id != rel.rel_id for r in after)
        # system mode: still exists (history preserved)
        sys_rows = mod.temporal.relationships_as_of(
            ids["apple"], at=after_at,
            mode=TemporalMode.SYSTEM_TIME)
        assert any(r.rel_id == rel.rel_id for r in sys_rows)

    def test_end_validity_revision(self, env):
        _, mod, ids = env
        rel, _ = mod.record_relationship(
            ids["apple"], ids["nasdaq"], "RELATED_TO",
            evidence_refs=["ev-1"])
        updated = mod.relationships.invalidate(
            rel.rel_id, reason="agreement ended", at=ts(-10))
        assert updated.valid_to == ts(-10)
        assert updated.status.value == "invalidated"
        # append-only history captured the previous state
        revs = mod.revisions_of("relationship", rel.rel_id)
        assert revs and revs[-1]["version"] == rel.version
        # no longer in the active query; still in full history
        active = mod.relationships.query(from_id=ids["apple"],
                                         to_id=ids["nasdaq"])
        assert all(r.rel_id != rel.rel_id for r in active)
        all_rows = mod.relationships.query(
            from_id=ids["apple"], to_id=ids["nasdaq"],
            status=None)
        assert any(r.rel_id == rel.rel_id for r in all_rows)


class TestEventHistory:
    def test_event_revision_chain(self, env):
        _, mod, ids = env
        ev = mod.search_events("Vision Pro")[0]
        revs = mod.revisions_of("event", ev.event_id)
        assert len(revs) == 1
        assert revs[0]["snapshot"]["title"] == "Vision Pro"


class TestSnapshot:
    def test_snapshot_entity(self, env):
        _, mod, ids = env
        snap, created = mod.create_snapshot(
            scope="entity", subject=ids["apple"], at=ts(-1500))
        assert created is True
        assert snap.snapshot_id.startswith("snap-")
        assert snap.as_of == ts(-1500)
        assert snap.rows

    def test_snapshot_idempotent(self, env):
        _, mod, ids = env
        s1, c1 = mod.create_snapshot(
            scope="entity", subject=ids["apple"], at=ts(-1500))
        s2, c2 = mod.create_snapshot(
            scope="entity", subject=ids["apple"], at=ts(-1500))
        assert s1.snapshot_id == s2.snapshot_id
        assert c1 is True and c2 is False

    def test_snapshot_retrievable(self, env):
        _, mod, ids = env
        snap, _ = mod.create_snapshot(
            scope="facts", subject=ids["apple"], at=ts(-1500))
        again = mod.temporal.get_snapshot(snap.snapshot_id)
        assert again.digest == snap.digest

    def test_digest_changes_with_time(self, env):
        _, mod, ids = env
        s1, _ = mod.create_snapshot(
            scope="entity", subject=ids["apple"], at=ts(-2950))
        s2, _ = mod.create_snapshot(
            scope="entity", subject=ids["apple"], at=ts(-50))
        assert s1.digest != s2.digest

    def test_changes_between(self, env):
        _, mod, ids = env
        out = mod.temporal.changes_between(
            ids["apple"], ts(-2950), ts(-50))
        assert out["changed"] is True
        assert out["subject"] == ids["apple"]
        assert isinstance(out["added"], list)


class TestAnalysesAsOf:
    def test_future_analyses_excluded(self, env):
        _, mod, ids = env
        # analysis evaluated at -2000 → not visible at -2500
        early = mod.temporal.analyses_as_of(
            ids["apple"], at=ts(-2500))
        assert early == []
        later = mod.temporal.analyses_as_of(
            ids["apple"], at=ts(-1000))
        assert len(later) == 1
        assert later[0].title == "pre-earnings estimate"

    def test_historical_analyses_helper(self, env):
        _, mod, ids = env
        out = mod.temporal.historical_analyses(
            ids["apple"], at=ts(0))
        assert len(out) == 1
