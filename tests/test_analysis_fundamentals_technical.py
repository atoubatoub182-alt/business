"""Group C — fundamentals (explicit formulas) + technicals
(no look-ahead, warm-ups)."""

from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack, sample_bars  # noqa: E402

from omar_analysis import (  # noqa: E402
    FundamentalService,
    InsufficientDataError,
    TechnicalService,
    ValuationError,
)

D = Decimal


# ----------------------------------------------------------- fundamentals
def test_fundamental_formulas_are_explicit_and_exact():
    svc = FundamentalService()
    rep = svc.compute("fundamental:test:1", {
        "revenue": "1000", "cogs": "600",
        "operating_income": "150", "net_income": "100",
        "total_assets": "800", "total_liabilities": "400",
        "equity": "400", "total_debt": "200", "cash": "50",
        "current_assets": "300", "current_liabilities": "150",
        "inventory": "60", "ebit": "160", "tax_rate": "0.25",
        "interest_expense": "20",
        "operating_cash_flow": "130", "capex": "30",
        "shares_basic": "50", "dividends_paid": "40",
        "revenue_prior": "900", "market_cap": "1000",
    })
    v = rep.value
    assert v("gross_margin") == D("0.4")            # (1000-600)/1000
    assert v("operating_margin") == D("0.15")
    assert v("net_margin") == D("0.1")
    assert v("roe") == D("0.25")
    assert v("roa") == D("0.125")
    assert v("current_ratio") == D("2")
    assert v("quick_ratio") == D("1.6")             # (300-60)/150
    assert v("debt_to_equity") == D("0.5")
    assert v("interest_coverage") == D("8")
    assert v("free_cash_flow") == D("100")
    assert v("fcf_yield") == D("0.1")
    assert v("payout_ratio") == D("0.4")
    assert v("eps") == D("2")                       # 100/50
    assert v("book_value_per_share") == D("8")      # (800-400)/50
    assert v("revenue_growth") == (D("100") / D("900")).quantize(
        D("0.0000000001")) or v("revenue_growth") == D("100") / D("900")
    # roic = 160*0.75 / (200+400-50) = 120/550
    assert v("roic") == D("120") / D("550")
    # formula transparency: every metric carries its formula+inputs
    d = rep.as_dict()
    assert d["metrics"]["gross_margin"]["formula"]
    assert d["metrics"]["gross_margin"]["inputs"]["revenue"] == "1000"


def test_missing_inputs_are_unevaluable_not_zero():
    svc = FundamentalService()
    rep = svc.compute("fundamental:test:2", {"revenue": "100"})
    # revenue alone cannot produce margins/returns
    assert "net_margin" in rep.unevaluable
    assert "roe" in rep.unevaluable
    assert rep.value("net_margin") is None          # NOT 0
    d = rep.as_dict()
    assert d["completeness"] < 1
    assert "revenue" in rep.missing["net_margin"] or \
        "net_income" in rep.missing["net_margin"]
    # zero denominators are reported, never div-by-zero crashes
    rep2 = svc.compute("fundamental:test:3",
                       {"revenue": "0", "net_income": "5"})
    assert "net_margin" in rep2.unevaluable
    assert any("revenue==0" in m for m in
               [rep2.missing.get("net_margin", ["?"])][0]) or \
        rep2.missing["net_margin"]


# ------------------------------------------------------------- technicals
def test_technical_warmups_are_none_not_zero():
    t = TechnicalService()
    closes = [Decimal(x) for x in
              range(1, 36)]                       # 35 points
    sma = t.sma(closes, 10)
    assert sma[:9] == [None] * 9
    assert sma[9] == D("5.5")                     # mean(1..10)
    ema = t.ema(closes, 10)
    assert ema[:9] == [None] * 9
    assert ema[9] is not None
    rsi = t.rsi(closes, 14)
    assert rsi[:14] == [None] * 14
    assert rsi[14] == D("100")                    # all gains
    macd_l, sig, hist = t.macd(closes)
    assert all(v is None for v in macd_l[:25])
    assert macd_l[25] is not None
    assert sig[25] is None                        # signal warm-up
    bb = t.bollinger(closes, 20)
    assert bb["upper"][18] is None and bb["upper"][19] is not None
    # not enough data → all None, no crash
    assert t.sma([1, 2, 3], 10) == [None, None, None]
    assert t.rsi([1, 2, 3], 14) == [None, None, None]


def test_no_lookahead_property():
    """Changing future values must not alter past outputs."""
    t = TechnicalService()
    base = [Decimal(100 + (i * 3 % 17) - 8) for i in range(60)]
    future_shocked = list(base)
    for i in range(40, 60):
        future_shocked[i] = Decimal(10000)

    def prefix(seq):
        return (t.sma(seq, 10)[:40], t.ema(seq, 10)[:40],
                t.rsi(seq, 14)[:40], t.macd(seq)[0][:40],
                t.rolling_volatility(seq, 20)[:40])

    a, b = prefix(base), prefix(future_shocked)
    for seq_a, seq_b in zip(a, b):
        assert seq_a == seq_b                     # identical prefix


def test_technical_bounds_and_shapes():
    t = TechnicalService()
    # alternating series → RSI mid-range, bounded [0,100]
    closes = [Decimal(100 + (5 if i % 2 else -5)) for i in range(80)]
    rsi = [v for v in t.rsi(closes, 14) if v is not None]
    assert rsi and all(D(0) <= v <= D(100) for v in rsi)
    # bollinger ordering: lower <= middle <= upper
    import random
    rnd = random.Random(7)
    series = [Decimal(100 + rnd.randint(-10, 10)) for _ in range(60)]
    bb = t.bollinger(series, 20)
    for lo, mid, up in zip(bb["lower"], bb["middle"], bb["upper"]):
        if lo is None:
            continue
        assert lo <= mid <= up
    # ATR positive on real bars
    bars = sample_bars("TECH", 40)
    from omar_market import Bar
    objs = [Bar(instrument_id="equity:XNAS:TECH", interval="1d",
                ts=b["ts"], open=Decimal(str(b["open"])),
                high=Decimal(str(b["high"])),
                low=Decimal(str(b["low"])),
                close=Decimal(str(b["close"])),
                volume=Decimal(str(b["volume"])))
            for b in bars]
    atr = t.atr([o.high for o in objs], [o.low for o in objs],
                [o.close for o in objs], 14)
    defined = [v for v in atr if v is not None]
    assert defined and all(v > 0 for v in defined)
    report = t.analyze(objs)
    assert report["no_lookahead"] is True
    assert report["points"] == 40
    assert report["rsi"]["warmup_points"] == 14


def test_insufficient_data_errors():
    t = TechnicalService()
    with pytest.raises(ValueError):
        t.sma([1, 2, 3], 0)
    with pytest.raises(ValueError):
        t.macd([1, 2, 3], fast=26, slow=12)
    with pytest.raises(InsufficientDataError):
        t.atr([1, 2], [1], [1, 2], 1)
