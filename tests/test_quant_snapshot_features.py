"""Phase 3 Group A tests — dataset snapshots and the causal feature
engine (warm-ups, no look-ahead, correct cache invalidation)."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack, sample_bars
from phase3_utils import make_qstack, service

from omar_quant import DatasetSnapshotService, FeatureDef, \
    FeatureService, SnapshotError


@pytest.fixture()
def qstack(tmp_path):
    eng, mods = make_qstack(tmp_path, ("data", "finance", "market",
                                       "analysis", "quant"))
    yield eng, mods
    eng.stop()


def _ingest(eng, instrument_id: str, symbol: str, n: int,
            *, start_day: int = 1, provider: str = "p1",
            currency: str = "USD"):
    bars = service(eng, "market.bars")
    records = [dict(r, currency=currency)
               for r in sample_bars(symbol, n, start_day=start_day)]
    bars.ingest(instrument_id, records, interval="1d",
                provider_id=provider)
    return bars


INSTR = "equity:XNAS:NVDA"


class TestSnapshots:
    def test_create_and_verify(self, qstack):
        eng, _ = qstack
        _ingest(eng, INSTR, "NVDA", 40)
        snap = service(eng, "quant.snapshot")
        ref = snap.create([INSTR], interval="1d",
                          start="2025-01-01T00:00:00+00:00",
                          end="2025-06-01T00:00:00+00:00")
        assert ref.bar_count == 40
        assert ref.content_hash and len(ref.content_hash) == 64
        assert "p1" in ref.providers
        rows = snap.load(ref)
        assert len(rows[INSTR]) == 40
        # persisted round-trip
        got = snap.get(ref.snapshot_id)
        assert got is not None and got.content_hash == ref.content_hash

    def test_empty_snapshot_refused(self, qstack):
        eng, _ = qstack
        snap = service(eng, "quant.snapshot")
        with pytest.raises(SnapshotError, match="no observations"):
            snap.create([INSTR], interval="1d",
                        start="2025-01-01T00:00:00+00:00",
                        end="2025-06-01T00:00:00+00:00")

    def test_changed_data_fails_verification(self, qstack):
        eng, _ = qstack
        bars = _ingest(eng, INSTR, "NVDA", 40)
        snap = service(eng, "quant.snapshot")
        ref = snap.create([INSTR], interval="1d",
                          start="2025-01-01T00:00:00+00:00",
                          end="2025-06-01T00:00:00+00:00")
        # a later ingest inside the window changes the dataset
        _ingest(eng, INSTR, "NVDA", 45)
        with pytest.raises(SnapshotError, match="changed since"):
            snap.load(ref)
        # explicit opt-out is possible but loud
        rows = snap.load(ref, verify=False)
        assert len(rows[INSTR]) == 45

    def test_missing_instrument_warns_not_fabricates(self, qstack):
        eng, _ = qstack
        _ingest(eng, INSTR, "NVDA", 30)
        snap = service(eng, "quant.snapshot")
        ref = snap.create([INSTR, "equity:XNAS:GHOST"], interval="1d",
                          start="2025-01-01T00:00:00+00:00",
                          end="2025-06-01T00:00:00+00:00")
        assert any("GHOST" in w for w in ref.warnings)
        rows = snap.load(ref)
        # key visible for the caller, but zero rows — never invented
        assert rows["equity:XNAS:GHOST"] == []

    def test_bad_range_rejected(self, qstack):
        eng, _ = qstack
        _ingest(eng, INSTR, "NVDA", 10)
        snap = service(eng, "quant.snapshot")
        with pytest.raises(SnapshotError, match="strictly before"):
            snap.create([INSTR], interval="1d",
                        start="2025-06-01T00:00:00+00:00",
                        end="2025-01-01T00:00:00+00:00")

    def test_deterministic_hash(self, tmp_path):
        """Same data → identical hash across engines."""
        e1, _ = make_qstack(tmp_path / "a", ("data", "finance",
                                             "market", "analysis",
                                             "quant"))
        e2, _ = make_qstack(tmp_path / "b", ("data", "finance",
                                             "market", "analysis",
                                             "quant"))
        try:
            _ingest(e1, INSTR, "NVDA", 25)
            _ingest(e2, INSTR, "NVDA", 25)
            r1 = service(e1, "quant.snapshot").create(
                [INSTR], interval="1d",
                start="2025-01-01T00:00:00+00:00",
                end="2025-06-01T00:00:00+00:00")
            r2 = service(e2, "quant.snapshot").create(
                [INSTR], interval="1d",
                start="2025-01-01T00:00:00+00:00",
                end="2025-06-01T00:00:00+00:00")
            assert r1.content_hash == r2.content_hash
        finally:
            e1.stop()
            e2.stop()


class TestFeatures:
    def test_warmup_is_none_not_zero(self, qstack):
        eng, _ = qstack
        _ingest(eng, INSTR, "NVDA", 40)
        feats = service(eng, "quant.features")
        vals = feats.compute(
            INSTR, [FeatureDef(name="f_sma_close_5", kind="sma",
                               params={"window": 5})])
        assert len(vals) == 40
        assert all(v.value is None and v.warmup for v in vals[:4])
        assert vals[4].value is not None and not vals[4].warmup

    def test_no_lookahead_future_mutation(self, qstack):
        """Changing a future bar must not alter earlier features."""
        eng, _ = qstack
        bars = _ingest(eng, INSTR, "NVDA", 30)
        feats = service(eng, "quant.features")
        d = FeatureDef(name="f_sma_close_5", kind="sma",
                       params={"window": 5})
        before = feats.compute(INSTR, [d])
        # correct the LAST bar (future relative to index 10)
        last = bars.get_range(INSTR, interval="1d", limit=500)[-1]
        bars.correct_bar(last.bar_id, close=last.close + 50,
                         reason="test correction")
        after = feats.compute(INSTR, [d])
        # past values identical, last value changed
        assert [v.value for v in before[:25]] == \
            [v.value for v in after[:25]]
        assert before[-1].value != after[-1].value

    def test_cache_correct_invalidation(self, qstack):
        eng, _ = qstack
        bars = _ingest(eng, INSTR, "NVDA", 30)
        feats = service(eng, "quant.features")
        d = FeatureDef(name="f_sma_close_5", kind="sma",
                       params={"window": 5})
        feats.compute(INSTR, [d])
        stats1 = feats.cache_stats()
        feats.compute(INSTR, [d])
        stats2 = feats.cache_stats()
        assert stats2["entries"] == stats1["entries"]  # hit, no grow
        last = bars.get_range(INSTR, interval="1d", limit=500)[-1]
        bars.correct_bar(last.bar_id, close=last.close + 10,
                         reason="invalidate")
        feats.compute(INSTR, [d])
        stats3 = feats.cache_stats()
        # fingerprint changed → new entry (old may be evicted)
        assert stats3["entries"] >= stats2["entries"]

    def test_rows_contain_market_and_feature_fields(self, qstack):
        eng, _ = qstack
        _ingest(eng, INSTR, "NVDA", 30)
        feats = service(eng, "quant.features")
        rows = feats.rows(INSTR, [FeatureDef(
            name="f_rsi_close_14", kind="rsi",
            params={"period": 14})])
        assert len(rows) == 30
        r = rows[-1]
        for k in ("open", "high", "low", "close", "volume",
                  "f_rsi_close_14"):
            assert k in r
        assert r["f_rsi_close_14"] is not None  # past warm-up

    def test_expression_to_feature_pipeline(self, qstack):
        eng, _ = qstack
        _ingest(eng, INSTR, "NVDA", 40)
        feats = service(eng, "quant.features")
        defs = feats.defs_for_expression(
            "sma(close, 5) > sma(close, 20)")
        assert [d.name for d in defs] == \
            ["f_sma_close_5", "f_sma_close_20"]
        from omar_quant import materialise, parse, ternary
        ast = materialise(parse(
            "sma(close, 5) > sma(close, 20)"))
        rows = feats.rows(INSTR, defs)
        decisions = [ternary(ast, r) for r in rows]
        assert decisions[0] is None          # warm-up → unevaluable
        assert any(d is True for d in decisions[1:])
        assert all(isinstance(d, (bool, type(None)))
                   for d in decisions)

    def test_feature_kinds_validate(self, qstack):
        eng, _ = qstack
        feats = service(eng, "quant.features")
        from omar_quant import FeatureError
        with pytest.raises(FeatureError, match="unknown feature"):
            feats.compute(INSTR, [FeatureDef(name="x",
                                             kind="voodoo")])
        with pytest.raises(FeatureError, match="requires param"):
            feats.compute(INSTR, [FeatureDef(name="x", kind="sma",
                                             params={})])
        with pytest.raises(FeatureError, match="outside"):
            feats.compute(INSTR, [FeatureDef(
                name="x", kind="sma", params={"window": 9999})])

    def test_batch_multi_instrument(self, qstack):
        eng, _ = qstack
        bars_svc = service(eng, "market.bars")
        bars_svc.ingest(
            "equity:XNAS:NVDA",
            sample_bars("NVDA", 25, start_price=100.0),
            interval="1d", provider_id="p1")
        bars_svc.ingest(
            "equity:XNAS:AAPL",
            sample_bars("AAPL", 25, start_price=500.0),
            interval="1d", provider_id="p1")
        feats = service(eng, "quant.features")
        d = FeatureDef(name="f_sma_close_5", kind="sma",
                       params={"window": 5})
        a = feats.compute("equity:XNAS:NVDA", [d])
        b = feats.compute("equity:XNAS:AAPL", [d])
        assert len(a) == len(b) == 25
        # different series → different values (not shared cache)
        assert a[-1].value != b[-1].value


def test_identical_prices_do_not_cross_instrument_feature_cache(qstack):
    eng, _ = qstack
    first = 'equity:XNAS:NVDA'
    second = 'equity:XNAS:AAPL'
    _ingest(eng, first, 'NVDA', 25)
    _ingest(eng, second, 'AAPL', 25)
    feats = service(eng, 'quant.features')
    definition = FeatureDef(name='f_sma_close_5', kind='sma', params={'window': 5})
    a = feats.compute(first, [definition])
    b = feats.compute(second, [definition])
    assert a and b and a[-1].value == b[-1].value
    assert all(value.instrument_id == first for value in a)
    assert all(value.instrument_id == second for value in b)
