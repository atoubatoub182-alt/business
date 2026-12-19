"""Event memory: dedup, ordering, multi-entity, revisions."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import EventNotFoundError, EventValidationError


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    try:
        yield engine, mod, ids
    finally:
        engine.stop()


class TestRecord:
    def test_record_event(self, env):
        _, mod, ids = env
        ev, created = mod.record_event(
            "earnings_release", "Q4 FY2026 results", ts(-1440),
            entity_ids=[ids["apple"]])
        assert created is True
        assert ev.event_id.startswith("evt-")
        assert mod.events.get(ev.event_id) == ev

    def test_dedup_identical_occurrence(self, env):
        _, mod, ids = env
        a, c1 = mod.record_event("earnings_release", "Q4 results",
                                 ts(-1440), entity_ids=[ids["apple"]])
        b, c2 = mod.record_event("earnings_release", "Q4 results",
                                 ts(-1440), entity_ids=[ids["apple"]])
        assert c1 is True and c2 is False
        assert a.event_id == b.event_id

    def test_different_entities_different_events(self, env):
        _, mod, ids = env
        a, _ = mod.record_event("earnings_release", "Q4", ts(-1440),
                                entity_ids=[ids["apple"]])
        b, _ = mod.record_event("earnings_release", "Q4", ts(-1440),
                                entity_ids=[ids["wire"]])
        assert a.event_id != b.event_id

    def test_explicit_dedup_key(self, env):
        _, mod, ids = env
        a, _ = mod.record_event("other", "custom", ts(-100),
                                dedup_key="my-key-1")
        b, _ = mod.record_event("other", "different title", ts(-50),
                                dedup_key="my-key-1")
        assert a.event_id == b.event_id

    def test_missing_required_fields(self, env):
        _, mod, ids = env
        with pytest.raises(EventValidationError):
            mod.record_event("earnings_release", "", ts(0))

    def test_get_missing_raises(self, env):
        _, mod, ids = env
        with pytest.raises(EventNotFoundError):
            mod.events.get("evt-" + "0" * 32)


class TestOrderingAndSearch:
    def test_search_orders_newest_first(self, env):
        _, mod, ids = env
        mod.record_event("corporate_action", "split", ts(-5000),
                         entity_ids=[ids["apple"]])
        mod.record_event("merger_acquisition", "deal", ts(-100),
                         entity_ids=[ids["apple"]])
        rows = mod.events.search(entity_id=ids["apple"])
        assert rows[0].occurred_at >= rows[1].occurred_at

    def test_search_by_type(self, env):
        _, mod, ids = env
        mod.record_event("central_bank_decision", "hike", ts(-200))
        mod.record_event("earnings_release", "q1", ts(-300))
        rows = mod.events.search(event_type="central_bank_decision")
        assert len(rows) == 1

    def test_search_time_range(self, env):
        _, mod, ids = env
        mod.record_event("economic_release", "cpi", ts(-5000))
        mod.record_event("economic_release", "jobs", ts(-100))
        rows = mod.events.search(event_type="economic_release",
                                 since=ts(-1000))
        assert len(rows) == 1
        assert rows[0].title == "jobs"

    def test_multi_entity_association(self, env):
        _, mod, ids = env
        ev, _ = mod.record_event(
            "merger_acquisition", "acq", ts(-100),
            entity_ids=[ids["apple"], ids["wire"]])
        assert len(mod.events.search(entity_id=ids["apple"])) == 1
        assert len(mod.events.search(entity_id=ids["wire"])) == 1

    def test_limit(self, env):
        _, mod, ids = env
        for i in range(8):
            mod.record_event("other", f"e{i}", ts(-1000 + i))
        assert len(mod.events.search(limit=3)) == 3


class TestRevision:
    def test_revise_preserves_original(self, env):
        _, mod, ids = env
        ev, _ = mod.record_event("regulatory_change", "old title",
                                 ts(-100), payload={"detail": "v1"})
        ev2 = mod.events.revise(ev.event_id, title="corrected title",
                                change_kind="source_correction")
        assert ev2.title == "corrected title"
        assert ev2.version == 2
        revs = mod.temporal.revisions_of("event", ev.event_id)
        assert revs[0]["snapshot"]["title"] == "old title"
        assert revs[0]["snapshot"]["payload"]["detail"] == "v1"

    def test_revise_merges_payload(self, env):
        _, mod, ids = env
        ev, _ = mod.record_event("other", "t", ts(-100),
                                 payload={"a": "1"})
        ev2 = mod.events.revise(ev.event_id, payload={"b": "2"})
        assert ev2.payload == {"a": "1", "b": "2"}

    def test_revise_noop(self, env):
        _, mod, ids = env
        ev, _ = mod.record_event("other", "t", ts(-100))
        assert mod.events.revise(ev.event_id) == ev
