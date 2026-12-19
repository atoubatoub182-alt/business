"""Group A — canonical instruments: identity, resolution, versioning,
linkage (memory/evidence), and validation boundaries."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack  # noqa: E402

from omar_finance import (  # noqa: E402
    AmbiguousInstrumentError,
    AssetClass,
    CanonicalInstrument,
    FinanceError,
    InstrumentConflictError,
    InstrumentNotFoundError,
    InstrumentService,
    InstrumentStatus,
    InstrumentValidationError,
    ResolutionStatus,
    normalize_exchange,
    normalize_symbol,
)


def finance_service(engine) -> InstrumentService:
    return engine.get_service("finance.instruments")


# --------------------------------------------------------------------- core
def test_register_is_idempotent_with_stable_id(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        a, created1 = svc.register("aapl", "equity", exchange="nasdaq",
                                   name="Apple Inc.", country="us",
                                   quote_currency="usd")
        b, created2 = svc.register("AAPL", AssetClass.EQUITY,
                                   exchange="XNAS", name="Apple Inc.")
        assert created1 is True
        assert created2 is False          # idempotent, no duplicate
        assert a.instrument_id == "equity:XNAS:AAPL"
        assert b.instrument_id == a.instrument_id
        assert a.symbol == "AAPL"         # normalized upper-case
        assert a.exchange == "XNAS"       # alias applied
        assert svc.count() == 1
    finally:
        engine.stop()


def test_update_bumps_version_and_writes_revision(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        inst, _ = svc.register("msft", "equity", exchange="XNAS",
                               name="Microsoft")
        updated, created = svc.register(
            "msft", "equity", exchange="XNAS",
            name="Microsoft Corporation", sector="Technology",
            reason="profile refresh")
        assert created is False
        assert updated.version == inst.version + 1
        revs = svc.revisions(updated.instrument_id)
        assert revs and int(revs[0]["version"]) == updated.version
        assert "name" in revs[0]["changed_json"]
        # unchanged re-register does NOT bump
        again, _ = svc.register("msft", "equity", exchange="XNAS",
                                name="Microsoft Corporation",
                                sector="Technology")
        assert again.version == updated.version
    finally:
        engine.stop()


def test_resolution_order_and_ambiguity(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        svc.register("vrtx", "equity", exchange="XNAS", name="Vertex")
        svc.register("vrtx", "equity", exchange="XLON",
                     name="Vertex PLC")
        svc.register("btc", "crypto", exchange="BINANCE",
                     name="Bitcoin")

        # symbol alone on two venues → AMBIGUOUS with both candidates
        res = svc.resolve("VRTX")
        assert res.status is ResolutionStatus.AMBIGUOUS
        assert set(res.candidates) == {
            "equity:XNAS:VRTX", "equity:XLON:VRTX"}

        # symbol+exchange disambiguates
        res2 = svc.resolve("VRTX", exchange="NASDAQ")
        assert res2.status is ResolutionStatus.EXACT
        assert res2.instrument_id == "equity:XNAS:VRTX"

        # canonical id wins outright
        res3 = svc.resolve("crypto:BINANCE:BTC")
        assert res3.status is ResolutionStatus.EXACT
        assert res3.matched_by.value == "instrument_id"

        # not found is explicit
        res4 = svc.resolve("NOPE")
        assert res4.status is ResolutionStatus.NOT_FOUND

        # asset-class filter disambiguates same symbol across classes
        svc.register("GLD", "etf", exchange="XNAS", name="Gold Trust")
        svc.register("GLD", "equity", exchange="XNYS", name="Gold Co")
        res5 = svc.resolve("GLD", asset_class="etf")
        assert res5.status is ResolutionStatus.EXACT
        assert res5.instrument_id == "etf:XNAS:GLD"
    finally:
        engine.stop()


def test_alias_and_name_resolution(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        inst, _ = svc.register("goog", "equity", exchange="XNAS",
                               name="Alphabet Inc.",
                               aliases=["Alphabet", "GOOG"])
        by_alias = svc.resolve("Alphabet")
        assert by_alias.status is ResolutionStatus.EXACT
        assert by_alias.instrument_id == inst.instrument_id
        by_name = svc.resolve("Alphabet Inc.")
        assert by_name.status is ResolutionStatus.EXACT
        # aliases are unique-indexed: adding alias is idempotent
        same, _ = svc.register("goog", "equity", exchange="XNAS",
                               name="Alphabet Inc.", aliases=["Alphabet"])
        assert "ALPHABET" in same.aliases
    finally:
        engine.stop()


def test_provider_symbol_mapping_and_conflict(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        a, _ = svc.register("shy", "etf", exchange="XNAS",
                            name="1-3 Yr Treasury")
        b, _ = svc.register("ief", "etf", exchange="XNAS",
                            name="7-10 Yr Treasury")
        svc.link_provider(a.instrument_id, "mock", "SHY")
        res = svc.resolve("", provider="mock", provider_symbol="shy")
        assert res.status is ResolutionStatus.EXACT
        assert res.instrument_id == a.instrument_id
        # conflicting re-link is an explicit error, never a silent move
        with pytest.raises(InstrumentConflictError):
            svc.link_provider(b.instrument_id, "mock", "SHY")
        # both instruments still resolve to their own identity
        assert svc.get(a.instrument_id).provider_symbols["mock"] == "SHY"
        assert svc.get(b.instrument_id).provider_symbols == {}
    finally:
        engine.stop()


def test_symbol_change_history_and_delisting(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        inst, _ = svc.register("fb", "equity", exchange="XNAS",
                               name="Meta")
        changed = svc.change_symbol(
            inst.instrument_id, "meta", reason="ticker change",
            source_ref="filing-8k")
        assert changed.symbol == "META"
        hist = svc.symbol_history(inst.instrument_id)
        assert len(hist) == 1
        assert hist[0].old_symbol == "FB" and hist[0].new_symbol == "META"
        assert hist[0].source_ref == "filing-8k"
        # old symbol still resolves (history-aware alias behavior)
        old = svc.resolve("FB", exchange="XNAS")
        assert old.status is ResolutionStatus.EXACT
        assert old.instrument_id == inst.instrument_id

        delisted = svc.set_status(inst.instrument_id,
                                  InstrumentStatus.DELISTED,
                                  reason="acquired")
        assert delisted.status is InstrumentStatus.DELISTED
        assert svc.get(inst.instrument_id).status is \
            InstrumentStatus.DELISTED
    finally:
        engine.stop()


def test_duplicates_reported_not_merged(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        a, _ = svc.register("BRK.B", "equity", exchange="XNYS",
                            name="Berkshire Class B")
        b, _ = svc.register("BRK-B", "equity", exchange="XNYS",
                            name="Berkshire B (provider form)")
        assert a.instrument_id != b.instrument_id
        dups = svc.duplicates()
        assert any(set(g["instrument_ids"]) == {
            a.instrument_id, b.instrument_id} for g in dups)
        # never silently merged — both still present
        assert svc.count() == 2
    finally:
        engine.stop()


def test_search_is_bounded_and_filtered(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        for s in ("aaa", "aab", "abb", "zzz"):
            svc.register(s, "equity", exchange="XNAS", name=f"Corp {s}")
        hits = svc.search("aa")
        assert 2 <= len(hits) <= 25
        assert all(h.instrument_id.startswith("equity:") for h in hits)
        etfs = svc.search("zzz", asset_class="etf")
        assert etfs == []
        assert svc.search("") == []
        assert svc.search("aa", limit=1).__len__() == 1
    finally:
        engine.stop()


def test_validation_boundaries(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        with pytest.raises(InstrumentValidationError):
            svc.register("", "equity")
        with pytest.raises(InstrumentValidationError):
            svc.register("ok!", "equity")
        with pytest.raises(InstrumentValidationError):
            svc.register("ok", "real-estate-trust")
        with pytest.raises(FinanceError):
            svc.register("ok", "equity", quote_currency="dollars")
        with pytest.raises(InstrumentNotFoundError):
            svc.require("equity:XNAS:MISSING")
        with pytest.raises(InstrumentNotFoundError):
            svc.resolve_or_raise("BRK")   # nothing matches → not found
        # same ticker on two venues → resolution must refuse to guess
        svc.register("brk.a", "equity", exchange="XNYS", name="Berkshire")
        svc.register("brk.a", "equity", exchange="XLON", name="Berkshire")
        with pytest.raises(AmbiguousInstrumentError):
            svc.resolve_or_raise("BRK.A")
        assert svc.resolve_or_raise(
            "BRK.A", exchange="NYSE").exchange == "XNYS"
    finally:
        engine.stop()


def test_acquire_interop(tmp_path):
    engine, _ = make_stack(tmp_path)
    try:
        svc = finance_service(engine)
        inst, _ = svc.register("eurusd", "fx", exchange="FOREX",
                               name="EUR/USD", base_currency="EUR",
                               quote_currency="USD")
        acq = inst.to_acquire_instrument()
        assert acq.instrument_id == "fx:FOREX:EURUSD"
        assert acq.asset_class.value == "fx"
        assert acq.base_currency == "EUR"
    finally:
        engine.stop()


# ------------------------------------------------------------- integration
def test_memory_and_evidence_linkage(tmp_path):
    engine, _ = make_stack(
        tmp_path, ("data", "evidence", "memory", "finance"))
    try:
        svc = finance_service(engine)
        inst, _ = svc.register("nvda", "equity", exchange="XNAS",
                               name="NVIDIA Corporation", country="us")
        assert inst.memory_entity_id, "memory entity must be linked"
        reg = engine.get_service("memory.entity_registry")
        entities = reg.find_by_identifier(
            "instrument", inst.instrument_id)
        assert entities and entities[0].entity_id == inst.memory_entity_id
        assert inst.evidence_refs, "provenance claim must be recorded"
        claims = engine.get_service("claims.registry")
        claim = claims.get(inst.evidence_refs[0]) \
            if hasattr(claims, "get") else None
        if claim is not None:
            assert claim.subject == inst.instrument_id
            assert claim.predicate == "canonical_identity"
    finally:
        engine.stop()


def test_finance_module_lifecycle_and_health(tmp_path):
    engine, _ = make_stack(
        tmp_path, ("data", "acquire", "finance"))
    try:
        assert engine.get_service("finance.calendars") is not None
        caps = engine.get_service("finance.capabilities")
        report = caps.status_report()
        assert report["providers"] >= 6        # acquire default fleet
        # discovery is honest: only DECLARED support is returned
        found = caps.discover(category="market_data")
        assert any(c.provider_id == "coingecko" for c in found)
        assert all("market_data" in c.data_categories for c in found)
        news_only = caps.discover(category="news")
        assert any(c.provider_id == "rss_news" for c in news_only)
        # nothing claims capabilities it didn't declare
        for c in caps.list():
            if c.provider_id == "sec_edgar":
                assert "market_data" not in c.data_categories
                assert "fundamentals" in c.data_categories
        assert caps.supports(category="macro") is True
        assert caps.supports(category="nonexistent") is False
        mod = engine.get_service("finance.instruments")
        health = engine.health().component("module.finance.core")
        assert health is not None
        assert health.status.value == "OK", health.as_dict() \
            if hasattr(health, "as_dict") else health
        assert mod is not None
    finally:
        engine.stop()
