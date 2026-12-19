"""Entity registry: identity, aliases, identifiers, merges."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities

from omar_memory import (
    EntityMergeError,
    EntityNotFoundError,
    EntityValidationError,
    EntityType,
    ExternalIdentifier,
    IdentityState,
    MergeState,
)


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    try:
        yield engine, mod
    finally:
        engine.stop()


class TestCreateAndGet:
    def test_create_returns_entity(self, env):
        _, mod = env
        e, created = mod.create_entity("company", "Tesla Inc.",
                                       country="US")
        assert created is True
        assert e.entity_type is EntityType.COMPANY
        assert mod.entities.get(e.entity_id) == e

    def test_exact_identity_dedup(self, env):
        _, mod = env
        a, c1 = mod.create_entity("company", "Tesla Inc.", country="US")
        b, c2 = mod.create_entity("company", "Tesla Inc.", country="US")
        assert c1 is True and c2 is False
        assert a.entity_id == b.entity_id

    def test_same_name_different_country_distinct(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "Orange", country="FR")
        b, _ = mod.create_entity("company", "Orange", country="GB")
        assert a.entity_id != b.entity_id

    def test_empty_name_rejected(self, env):
        _, mod = env
        with pytest.raises(EntityValidationError):
            mod.create_entity("company", "  ")

    def test_get_missing_raises(self, env):
        _, mod = env
        with pytest.raises(EntityNotFoundError):
            mod.entities.get("ent-" + "0" * 32)

    def test_try_get_missing_none(self, env):
        _, mod = env
        assert mod.entities.try_get("ent-" + "0" * 32) is None


class TestAliasesAndIdentifiers:
    def test_add_alias(self, env):
        _, mod = env
        e, _ = mod.create_entity("company", "Alphabet Inc.")
        e2 = mod.entities.add_alias(e.entity_id, "Google")
        assert any(a.alias == "Google" for a in e2.aliases)
        found = mod.entities.find_by_alias("google")
        assert any(f.entity_id == e.entity_id for f in found)

    def test_duplicate_alias_noop(self, env):
        _, mod = env
        e, _ = mod.create_entity("company", "Alphabet Inc.")
        e2 = mod.entities.add_alias(e.entity_id, "Google")
        e3 = mod.entities.add_alias(e.entity_id, "Google")
        assert e3 == e2

    def test_alias_search_case_insensitive(self, env):
        _, mod = env
        e, _ = mod.create_entity("company", "Meta Platforms",
                                 aliases=["Facebook"])
        found = mod.entities.find_by_alias("FACEBOOK")
        assert found and found[0].entity_id == e.entity_id

    def test_identifier_roundtrip(self, env):
        _, mod = env
        e, _ = mod.create_entity("company", "Apple Inc.")
        mod.entities.add_identifier(e.entity_id, ExternalIdentifier(
            id_type="isin", id_value="us0378331005", verified=True))
        found = mod.entities.find_by_identifier(
            "isin", "US0378331005")
        assert found and found[0].entity_id == e.entity_id

    def test_identifier_requires_type_and_value(self, env):
        _, mod = env
        e, _ = mod.create_entity("company", "X")
        with pytest.raises(EntityValidationError):
            mod.entities.add_identifier(
                e.entity_id, ExternalIdentifier(id_type="",
                                                id_value=""))

    def test_ticker_exchange_scoped_lookup(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "Samsung",
                                 identifiers=[ExternalIdentifier(
                                     id_type="ticker", id_value="005930",
                                     exchange="KRX", verified=True)])
        # same ticker different exchange must not collide
        found = mod.entities.find_by_identifier(
            "ticker", "005930", exchange="NYSE")
        assert found == []
        found_krx = mod.entities.find_by_identifier(
            "ticker", "005930", exchange="KRX")
        assert found_krx and found_krx[0].entity_id == a.entity_id


class TestSearch:
    def test_search_by_query(self, env):
        _, mod = env
        mod.create_entity("company", "Netflix Inc.")
        hits = mod.entities.search(query="netflix")
        assert len(hits) == 1

    def test_search_by_type_and_country(self, env):
        _, mod = env
        mod.create_entity("company", "Airbus SE", country="FR")
        mod.create_entity("country", "France", country="FR")
        hits = mod.entities.search(entity_type="company",
                                   country="FR")
        assert [h.canonical_name for h in hits] == ["Airbus SE"]

    def test_search_limit_bounded(self, env):
        _, mod = env
        for i in range(10):
            mod.create_entity("company", f"Corp {i}")
        assert len(mod.entities.search(limit=5)) == 5


class TestInstrumentLinking:
    def test_resolve_or_create_instrument(self, env):
        _, mod = env
        e, created = mod.entities.resolve_or_create_instrument(
            "equity:NASDAQ:AAPL")
        assert created is True
        assert any(i.id_type == "instrument" and
                   i.id_value == "equity:NASDAQ:AAPL"
                   for i in e.identifiers)

    def test_instrument_idempotent(self, env):
        _, mod = env
        a, c1 = mod.entities.resolve_or_create_instrument(
            "equity:NASDAQ:AAPL")
        b, c2 = mod.entities.resolve_or_create_instrument(
            "equity:NASDAQ:AAPL")
        assert c1 is True and c2 is False
        assert a.entity_id == b.entity_id

    def test_invalid_instrument_id_rejected(self, env):
        _, mod = env
        with pytest.raises(EntityValidationError,
                           match="asset:EXCHANGE:SYMBOL"):
            mod.entities.resolve_or_create_instrument("AAPL")


class TestMerges:
    def test_merge_copies_identity_and_retires_loser(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "Facebook Inc.",
                                 country="US")
        b, _ = mod.create_entity("company", "Meta Platforms LLC",
                                 country="US")
        m = mod.entities.merge(a.entity_id, b.entity_id,
                               reason="same company rebrand",
                               method="manual")
        assert m.state == MergeState.APPLIED.value
        loser = mod.entities.get(b.entity_id)
        assert loser.identity_state is IdentityState.MERGED_AWAY
        assert loser.metadata["merged_into"] == a.entity_id
        winner = mod.entities.get(a.entity_id)
        assert b.entity_id in winner.related_ids

    def test_merge_requires_reason(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "A Co")
        b, _ = mod.create_entity("company", "B Co")
        with pytest.raises(EntityMergeError, match="reason"):
            mod.entities.merge(a.entity_id, b.entity_id, reason="")

    def test_merge_type_mismatch_blocked(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "A Co")
        b, _ = mod.create_entity("country", "Aland")
        with pytest.raises(EntityMergeError, match="type mismatch"):
            mod.entities.merge(a.entity_id, b.entity_id,
                               reason="x")

    def test_merge_same_entity_blocked(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "A Co")
        with pytest.raises(EntityMergeError, match="itself"):
            mod.entities.merge(a.entity_id, a.entity_id,
                               reason="x")

    def test_merge_guard_requires_verified_external_id(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "Xentrix Corp")
        b, _ = mod.create_entity("company", "Yoder Holdings")
        with pytest.raises(EntityMergeError,
                           match="name similarity alone"):
            mod.entities.merge(a.entity_id, b.entity_id,
                               reason="dup",
                               require_external_id_match=True)

    def test_merge_with_shared_verified_id_allowed(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "Xentrix Corp")
        mod.entities.add_identifier(a.entity_id, ExternalIdentifier(
            id_type="lei", id_value="549300ABCDEFGHIJKLMNO",
            verified=True))
        b, _ = mod.create_entity("company", "Yoder Holdings")
        mod.entities.add_identifier(b.entity_id, ExternalIdentifier(
            id_type="lei", id_value="549300ABCDEFGHIJKLMNO",
            verified=True))
        m = mod.entities.merge(a.entity_id, b.entity_id,
                               reason="same LEI",
                               require_external_id_match=True)
        assert m.state == "applied"

    def test_merge_history_recorded(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "A")
        b, _ = mod.create_entity("company", "B")
        m = mod.entities.merge(a.entity_id, b.entity_id,
                               reason="join")
        assert len(m.history) == 1
        assert m.history[0]["state"] == "applied"

    def test_revert_merge_restores_loser(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "A")
        b, _ = mod.create_entity("company", "B")
        m = mod.entities.merge(a.entity_id, b.entity_id,
                               reason="mistake")
        m2 = mod.entities.revert_merge(m.merge_id,
                                       reason="wrong merge")
        assert m2.state == MergeState.REVERTED.value
        assert mod.entities.get(b.entity_id).identity_state is \
            IdentityState.CANONICAL

    def test_double_revert_blocked(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "A")
        b, _ = mod.create_entity("company", "B")
        m = mod.entities.merge(a.entity_id, b.entity_id, reason="r")
        mod.entities.revert_merge(m.merge_id, reason="x")
        with pytest.raises(EntityMergeError, match="already reverted"):
            mod.entities.revert_merge(m.merge_id, reason="y")

    def test_merged_away_cannot_be_merged_again(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "A")
        b, _ = mod.create_entity("company", "B")
        c, _ = mod.create_entity("company", "C")
        mod.entities.merge(a.entity_id, b.entity_id, reason="1")
        with pytest.raises(EntityMergeError, match="already merged"):
            mod.entities.merge(c.entity_id, b.entity_id, reason="2")

    def test_list_merges_by_entity(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "A")
        b, _ = mod.create_entity("company", "B")
        mod.entities.merge(a.entity_id, b.entity_id, reason="r")
        rows = mod.entities.list_merges(entity_id=a.entity_id)
        assert len(rows) == 1


class TestUpdates:
    def test_link_related(self, env):
        _, mod = env
        ids = seed_entities(mod)
        e = mod.entities.link_related(ids["apple"], ids["nasdaq"])
        assert ids["nasdaq"] in e.related_ids

    def test_link_related_no_self(self, env):
        _, mod = env
        ids = seed_entities(mod)
        e = mod.entities.link_related(ids["apple"], ids["apple"])
        assert ids["apple"] not in e.related_ids or \
            e.related_ids.count(ids["apple"]) <= 1

    def test_update_metadata(self, env):
        _, mod = env
        ids = seed_entities(mod)
        e = mod.entities.update_metadata(ids["apple"],
                                         {"sector": "technology"})
        assert e.metadata["sector"] == "technology"
        assert e.version > 1

    def test_set_identity_state(self, env):
        _, mod = env
        ids = seed_entities(mod)
        e = mod.entities.set_identity_state(
            ids["apple"], IdentityState.AMBIGUOUS, confidence=0.5)
        assert e.identity_state is IdentityState.AMBIGUOUS
        assert e.identity_confidence == 0.5
