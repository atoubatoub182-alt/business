"""Group A — calendars (trading-day arithmetic) and Decimal money."""

from __future__ import annotations

import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from omar_finance import (  # noqa: E402
    CalendarError,
    CalendarRegistry,
    CurrencyError,
    CurrencyMismatchError,
    MarketCalendar,
    Money,
    calendar_from_config,
    minor_units,
    normalize_exchange,
    normalize_symbol,
    to_decimal,
    us_holidays,
)


# ---------------------------------------------------------------- calendars
def test_nyse_holidays_rule_based():
    # July 4 2026 is a Saturday → observed Friday July 3
    h26 = us_holidays(2026)
    assert date(2026, 7, 3) in h26
    assert date(2026, 7, 4) not in h26        # Saturday anyway
    # Christmas 2026 = Friday
    assert date(2026, 12, 25) in h26
    # Good Friday 2026 = April 3
    assert date(2026, 4, 3) in h26
    # Juneteenth observed
    assert date(2026, 6, 19) in h26
    # no weekend dates leak into the set
    assert all(d.weekday() < 5 for d in h26)


def test_next_prev_trading_day_across_weekend_and_holiday():
    cal = CalendarRegistry().get("NYSE")
    # Friday before Independence Day weekend 2026: Jul 3 is a holiday
    assert not cal.is_trading_day(date(2026, 7, 3))
    assert cal.is_trading_day(date(2026, 7, 2))
    # next trading day from Thu Jul 2 → Mon Jul 6 (Fri 3 holiday,
    # Sat/Sun weekend)
    assert cal.next_trading_day(date(2026, 7, 2)) == date(2026, 7, 6)
    assert cal.previous_trading_day(date(2026, 7, 6)) == date(2026, 7, 2)
    # plain weekend
    assert cal.next_trading_day(date(2026, 7, 10)) == date(2026, 7, 13)  # Fri→Mon
    assert cal.is_trading_day(date(2026, 7, 10))


def test_calendar_24x7_and_fx():
    reg = CalendarRegistry()
    crypto = reg.get("crypto")               # asset-class fallback
    assert crypto.code == "24X7"
    assert crypto.is_trading_day(date(2026, 7, 5))   # Sunday
    fx = reg.get("FX")
    assert not fx.is_trading_day(date(2026, 7, 5))   # Sunday closed
    assert fx.is_trading_day(date(2026, 7, 6))


def test_trading_days_bounded_and_errors():
    cal = CalendarRegistry().get("NYSE")
    days = cal.trading_days(date(2026, 7, 1), date(2026, 7, 10))
    assert days == [date(2026, 7, 1), date(2026, 7, 2),
                    date(2026, 7, 6), date(2026, 7, 7),
                    date(2026, 7, 8), date(2026, 7, 9),
                    date(2026, 7, 10)]
    with pytest.raises(CalendarError):
        cal.trading_days(date(2026, 7, 10), date(2026, 7, 1))
    with pytest.raises(CalendarError):
        cal.trading_days(date(2000, 1, 1), date(2100, 1, 1), limit=5)
    with pytest.raises(CalendarError):
        CalendarRegistry().get("NASDAQ-NOPE")


def test_custom_calendar_config():
    cal = calendar_from_config({
        "code": "XBUE", "name": "Buenos Aires",
        "timezone": "America/Argentina/Buenos_Aires",
        "weekend": [5, 6], "holidays": ["2026-06-08"],
        "sessions": [["11:00", "17:00"]],
    })
    assert not cal.is_trading_day(date(2026, 6, 8))
    assert cal.is_trading_day(date(2026, 6, 9))
    assert cal.session_bounds(date(2026, 6, 9)) == (("11:00", "17:00"),)
    reg = CalendarRegistry()
    reg.register(cal)
    assert reg.get("xbue").code == "XBUE"
    with pytest.raises(CalendarError):
        calendar_from_config({"code": ""})
    with pytest.raises(CalendarError):
        calendar_from_config({"code": "X", "weekend": [9]})


def test_add_holidays_extends_preset():
    reg = CalendarRegistry()
    reg.add_holidays("NYSE", ["2026-09-09"])   # venue-published closure
    cal = reg.get("NYSE")
    assert not cal.is_trading_day(date(2026, 9, 9))
    assert cal.is_trading_day(date(2026, 9, 10))


# ------------------------------------------------------------------- money
def test_money_arithmetic_and_currency_guards():
    a = Money.of("10.50", "USD")
    b = Money.of("2.25", "USD")
    assert (a + b).amount == Decimal("12.75")
    assert (a - b).amount == Decimal("8.25")
    assert (a * 2).amount == Decimal("21.00")
    assert abs(Money.of("-3", "USD")).amount == Decimal("3")
    with pytest.raises(CurrencyMismatchError):
        a + Money.of("1", "EUR")
    with pytest.raises(CurrencyError):
        a * Money.of("2", "USD")          # Money×Money undefined
    with pytest.raises(CurrencyError):
        a / Money.zero("USD")
    ratio = a / b
    assert ratio.currency == "XXX"        # dimensionless
    assert ratio.amount.quantize(Decimal("0.01")) == Decimal("4.67")


def test_money_quantize_by_currency():
    jpy = Money.of("1234.56", "JPY").quantized()
    assert jpy.amount == Decimal("1235")            # 0 minor units
    kwd = Money.of("1.23456", "KWD").quantized()
    assert kwd.amount == Decimal("1.235")           # 3 minor units
    usd = Money.of("1.005", "USD").quantized()
    assert usd.amount == Decimal("1.01")            # half-up
    assert Money.of("1", "USD").as_str() == "1.00 USD"
    assert Money.of("100", "JPY").as_str() == "100 JPY"
    assert minor_units("JPY") == 0
    assert minor_units("XYZ") is None              # unknown → caller decides


def test_to_decimal_boundaries():
    assert to_decimal("1.10") == Decimal("1.10")
    assert to_decimal(3) == Decimal(3)
    assert to_decimal(0.1) == Decimal("0.1")       # via str, no binary drift
    assert to_decimal(Decimal("2.5")) == Decimal("2.5")
    with pytest.raises(CurrencyError):
        to_decimal(True)
    with pytest.raises(CurrencyError):
        to_decimal("abc")
    with pytest.raises(CurrencyError):
        to_decimal(None)
    with pytest.raises(CurrencyError):
        Money.of("1", "dollars")


# ------------------------------------------------------------------ symbols
def test_symbol_and_exchange_normalization():
    assert normalize_symbol("  brk.b ") == "BRK.B"
    assert normalize_exchange("nasdaq") == "XNAS"
    assert normalize_exchange("NYSE") == "XNYS"
    assert normalize_exchange("") == ""
    with pytest.raises(Exception):
        normalize_symbol("")
    with pytest.raises(Exception):
        normalize_symbol("BAD SYM")
