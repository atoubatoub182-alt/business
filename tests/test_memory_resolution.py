"""Entity resolution: normalization, matching, ambiguity, rejection."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities

from omar_memory import (
    EntityResolutionService,
    EntityType,
    ExternalIdentifier,
    ResolutionMethod,
    ResolutionState,
    jaccard,
    token_set,
)


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    try:
        yield engine, mod
    finally:
        engine.stop()


class TestSimilarityHelpers:
    def test_jaccard_identical(self):
        assert jaccard(token_set("Apple Inc"), token_set("Apple Inc")) \
            == 1.0

    def test_jaccard_disjoint(self):
        assert jaccard(token_set("apple"), token_set("microsoft")) == 0.0

    def test_jaccard_empty(self):
        assert jaccard(frozenset(), token_set("x")) == 0.0


class TestResolve:
    def test_exact_name_resolves(self, env):
        _, mod = env
        ids = seed_entities(mod)
        r = mod.resolution.resolve("Apple")
        assert r.state is ResolutionState.RESOLVED
        assert r.resolved_entity_id == ids["apple"]
        assert r.method is ResolutionMethod.EXACT_NAME

    def test_legal_suffix_variant_resolves(self, env):
        _, mod = env
        ids = seed_entities(mod)
        r = mod.resolution.resolve("Apple Incorporation")
        assert r.state is ResolutionState.RESOLVED
        assert r.resolved_entity_id == ids["apple"]

    def test_verified_external_id_resolves(self, env):
        _, mod = env
        ids = seed_entities(mod)
        r = mod.resolution.resolve(
            "Apple Holdings",
            identifiers=[{"id_type": "ticker", "id_value": "AAPL",
                          "exchange": "NASDAQ", "verified": True}])
        assert r.state is ResolutionState.RESOLVED
        assert r.method is ResolutionMethod.VERIFIED_EXTERNAL_ID

    def test_conflicting_external_id_rejected(self, env):
        _, mod = env
        ids = seed_entities(mod)
        mod.entities.add_identifier(ids["apple"], ExternalIdentifier(
            id_type="isin", id_value="US0378331005", verified=True))
        r = mod.resolution.resolve(
            "Apple",
            identifiers=[{"id_type": "isin",
                          "id_value": "US1111111111",
                          "verified": True}])
        assert r.state is ResolutionState.REJECTED
        assert any("isin" in c for c in r.conflicting_attributes)

    def test_ambiguous_same_name_two_entities(self, env):
        _, mod = env
        mod.create_entity("company", "Orange", country="FR")
        mod.create_entity("company", "Orange", country="GB")
        r = mod.resolution.resolve("Orange")
        assert r.state is ResolutionState.AMBIGUOUS
        assert len(r.candidates) == 2

    def test_similar_name_never_resolves_automatically(self, env):
        _, mod = env
        mod.create_entity("company", "Global Telecom")
        r = mod.resolution.resolve("Global Telecommunications")
        # exact mismatch + no verified id → not resolved
        assert r.state in (ResolutionState.AMBIGUOUS,
                           ResolutionState.UNRESOLVED)
        assert r.resolved_entity_id is None

    def test_no_match_unresolved(self, env):
        _, mod = env
        r = mod.resolution.resolve("Completely Unknown Firm")
        assert r.state is ResolutionState.UNRESOLVED

    def test_create_if_missing(self, env):
        _, mod = env
        r = mod.resolution.resolve("Brand New Co",
                                   entity_type=EntityType.COMPANY,
                                   create_if_missing=True)
        assert r.state is ResolutionState.NEW
        assert r.created_entity_id is not None
        assert mod.entities.try_get(r.created_entity_id) is not None

    def test_create_if_missing_requires_type(self, env):
        _, mod = env
        from omar_memory import EntityValidationError
        with pytest.raises(EntityValidationError,
                           match="entity_type required"):
            mod.resolution.resolve("Mystery", create_if_missing=True)

    def test_empty_name_rejected(self, env):
        _, mod = env
        from omar_memory import EntityValidationError
        with pytest.raises(EntityValidationError):
            mod.resolution.resolve("   ")

    def test_country_conflict_rejected(self, env):
        _, mod = env
        mod.create_entity("company", "Somewhere Corp", country="US")
        r = mod.resolution.resolve("Somewhere Corp", country="JP")
        assert r.state is ResolutionState.REJECTED
        assert any("country" in c for c in r.conflicting_attributes)


class TestDuplicateCheck:
    def test_duplicate_check_flags_match(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "Twin Corp", country="US")
        b, _ = mod.create_entity("company", "Twin Corporation",
                                 country="US")
        out = mod.resolution.check_duplicate(a.entity_id, b.entity_id)
        assert out["state"] == "ambiguous"
        assert "norm_name" in out["matched_attributes"] or \
            "token_similarity" in out["matched_attributes"]
        assert out["note"].startswith("review required")

    def test_duplicate_check_rejects_conflicts(self, env):
        _, mod = env
        a, _ = mod.create_entity("company", "Twin Corp", country="US")
        b, _ = mod.create_entity("company", "Twin Corp", country="JP")
        out = mod.resolution.check_duplicate(a.entity_id, b.entity_id)
        assert out["state"] == "rejected"
        assert "country" in out["conflicting_attributes"]


class TestDecide:
    def test_decide_reject(self, env):
        _, mod = env
        mod.create_entity("company", "Dup One")
        mod.create_entity("company", "Dup Two")
        r = mod.resolution.resolve("Dup One")
        # force ambiguity
        assert r.state in (ResolutionState.RESOLVED,
                           ResolutionState.AMBIGUOUS)
        out = mod.resolution.decide(r, decision="reject",
                                    reason="not duplicates")
        assert out == ResolutionState.REJECTED.value

    def test_decide_resolve_requires_entity(self, env):
        _, mod = env
        from omar_memory import EntityAmbiguityError
        r = mod.resolution.resolve("Nothing Matches At All")
        with pytest.raises(EntityAmbiguityError):
            mod.resolution.decide(r, decision="resolve")

    def test_decide_resolve_returns_chosen(self, env):
        _, mod = env
        ids = seed_entities(mod)
        r = mod.resolution.resolve("Apple")
        out = mod.resolution.decide(r, decision="resolve",
                                    entity_id=ids["apple"])
        assert out == ids["apple"]

    def test_ambiguity_counter_increments(self, env):
        _, mod = env
        mod.create_entity("company", "Ambiguous Corp", country="US")
        mod.create_entity("company", "Ambiguous Corp", country="JP")
        r = mod.resolution.resolve("Ambiguous Corp")
        assert r.state is ResolutionState.AMBIGUOUS
        stats = mod.resolution.stats()
        assert stats["ambiguities_detected"] >= 1


class TestInstrumentResolution:
    def test_instrument_entity_resolution(self, env):
        _, mod = env
        mod.entities.resolve_or_create_instrument(
            "equity:NASDAQ:MSFT")
        r = mod.resolution.resolve(
            "MSFT",
            identifiers=[{"id_type": "instrument",
                          "id_value": "equity:NASDAQ:MSFT",
                          "verified": True}])
        assert r.state is ResolutionState.RESOLVED
        assert r.method is ResolutionMethod.VERIFIED_EXTERNAL_ID
