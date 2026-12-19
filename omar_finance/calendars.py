"""Market calendars — deterministic trading-day arithmetic.

Presets: ``24x7`` (crypto), ``FX`` (Mon–Fri), ``NYSE`` (weekends +
US exchange holidays computed by rule for 2000–2100), plus custom
calendars built from weekend days + holiday sets. No network, no
third-party calendar libraries.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable, Mapping, Sequence

from .errors import CalendarError

# US federal holiday observance rules (weekday-shifted) — sufficient
# for NYSE-style closures; Good Friday and the Saturday Juneteenth
# observance handled explicitly.


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    delta = (weekday - d.weekday()) % 7
    return d + timedelta(days=delta + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year, month, 28)
    while d.month == month:
        nxt = d + timedelta(days=1)
        if nxt.month != month:
            break
        d = nxt
    while d.weekday() != weekday:
        d -= timedelta(days=1)
    return d


def _easter(year: int) -> date:
    """Anonymous Gregorian algorithm (Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def us_holidays(year: int) -> frozenset[date]:
    """NYSE-observed US market holidays for one year (rule-based)."""
    out: set[date] = set()

    def observed(d: date) -> date:
        if d.weekday() == 5:            # Saturday → Friday
            return d - timedelta(days=1)
        if d.weekday() == 6:            # Sunday → Monday
            return d + timedelta(days=1)
        return d

    out.add(observed(date(year, 1, 1)))                      # New Year
    out.add(_nth_weekday(year, 1, 0, 3))                     # MLK
    out.add(_nth_weekday(year, 2, 0, 3))                     # Presidents
    out.add(_easter(year) - timedelta(days=2))               # Good Friday
    out.add(_last_weekday(year, 5, 0))                       # Memorial
    if year >= 2022:
        jun19 = date(year, 6, 19)
        out.add(observed(jun19) if jun19.weekday() in (5, 6)
                else jun19)                                  # Juneteenth
    out.add(observed(date(year, 7, 4)))                      # Independence
    out.add(_nth_weekday(year, 9, 0, 1))                     # Labor
    out.add(_nth_weekday(year, 11, 3, 4))                    # Thanksgiving
    out.add(observed(date(year, 12, 25)))                    # Christmas
    return frozenset(d for d in out if d.weekday() < 5)


@dataclass
class MarketCalendar:
    """Trading-day arithmetic for one market."""

    code: str
    name: str = ""
    timezone: str = "UTC"
    weekend: tuple[int, ...] = (5, 6)          # Mon=0 … Sun=6
    holidays: frozenset[date] = frozenset()
    #: hour ranges (local) for session boundaries; empty = all-day market
    sessions: tuple[tuple[str, str], ...] = ()
    #: inclusive year range for which holidays were generated
    holiday_years: tuple[int, int] = (0, 0)

    def is_weekend(self, d: date) -> bool:
        return d.weekday() in self.weekend

    def is_holiday(self, d: date) -> bool:
        return d in self.holidays

    def is_trading_day(self, d: date) -> bool:
        return not self.is_weekend(d) and not self.is_holiday(d)

    def next_trading_day(self, d: date, *, inclusive: bool = False) -> date:
        cur = d if inclusive else d + timedelta(days=1)
        for _ in range(366 * 4):               # bounded: never hang
            if self.is_trading_day(cur):
                return cur
            cur += timedelta(days=1)
        raise CalendarError(
            "no trading day found within 4 years",
            context={"calendar": self.code, "from": d.isoformat()})

    def previous_trading_day(self, d: date, *, inclusive: bool = False) -> date:
        cur = d if inclusive else d - timedelta(days=1)
        for _ in range(366 * 4):
            if self.is_trading_day(cur):
                return cur
            cur -= timedelta(days=1)
        raise CalendarError(
            "no trading day found within 4 years",
            context={"calendar": self.code, "from": d.isoformat()})

    def trading_days(self, start: date, end: date,
                     *, limit: int = 2000) -> list[date]:
        if end < start:
            raise CalendarError("end before start",
                                context={"start": start.isoformat(),
                                         "end": end.isoformat()})
        out: list[date] = []
        cur = start
        while cur <= end:
            if self.is_trading_day(cur):
                out.append(cur)
                if len(out) >= limit:
                    raise CalendarError(
                        "trading_days result exceeds limit",
                        context={"limit": limit})
            cur += timedelta(days=1)
        return out

    def session_bounds(self, d: date) -> tuple[tuple[str, str], ...]:
        """Local-time session windows for ``d`` (empty = all day)."""
        if not self.is_trading_day(d):
            return ()
        return self.sessions

    def as_dict(self) -> dict:
        return {
            "code": self.code, "name": self.name,
            "timezone": self.timezone, "weekend": list(self.weekend),
            "holidays": len(self.holidays),
            "holiday_years": list(self.holiday_years),
            "sessions": [list(s) for s in self.sessions],
        }


def _build_nyse(years: range) -> MarketCalendar:
    hol: set[date] = set()
    for y in years:
        hol |= set(us_holidays(y))
    return MarketCalendar(
        code="NYSE", name="New York Stock Exchange",
        timezone="America/New_York", weekend=(5, 6),
        holidays=frozenset(hol),
        sessions=(("09:30", "16:00"),),
        holiday_years=(years.start, years.stop - 1),
    )


class CalendarRegistry:
    """Preset + custom calendars, resolved by code (case-insensitive)."""

    def __init__(self, *, holiday_years: range = range(2000, 2101)) -> None:
        self._lock = __import__("threading").RLock()
        self._cals: dict[str, MarketCalendar] = {}
        self.register(MarketCalendar(
            code="24X7", name="Continuous (crypto/OTC)",
            timezone="UTC", weekend=(), holidays=frozenset(),
            sessions=(("00:00", "24:00"),)))
        self.register(MarketCalendar(
            code="FX", name="Foreign exchange (Mon–Fri)",
            timezone="UTC", weekend=(5, 6), holidays=frozenset(),
            sessions=(("00:00", "24:00"),)))
        self.register(_build_nyse(holiday_years))

    def register(self, cal: MarketCalendar) -> None:
        if not cal.code:
            raise CalendarError("calendar code required")
        with self._lock:
            self._cals[cal.code.upper()] = cal

    def get(self, code: str) -> MarketCalendar:
        key = str(code or "").strip().upper()
        with self._lock:
            cal = self._cals.get(key)
        if cal is None:
            # asset-class fallbacks keep callers honest but explicit
            fallback = {"CRYPTO": "24X7", "CRYPTOCURRENCY": "24X7",
                        "FX": "FX", "EQUITY": "NYSE", "ETF": "NYSE",
                        "INDEX": "NYSE"}.get(key)
            if fallback:
                return self.get(fallback)
            raise CalendarError(f"unknown calendar {code!r}",
                                context={"calendar": str(code)[:16]})
        return cal

    def codes(self) -> list[str]:
        with self._lock:
            return sorted(self._cals)

    def add_holidays(self, code: str, dates: Iterable[str | date]
                     ) -> MarketCalendar:
        """Extend a preset calendar with venue-published closures."""
        cal = self.get(code)
        extra: set[date] = set()
        for d in dates:
            extra.add(date.fromisoformat(str(d)) if not isinstance(d, date)
                      else d)
        merged = MarketCalendar(
            code=cal.code, name=cal.name, timezone=cal.timezone,
            weekend=cal.weekend, holidays=cal.holidays | extra,
            sessions=cal.sessions, holiday_years=cal.holiday_years)
        self.register(merged)
        return merged


def calendar_from_config(cfg: Mapping[str, object]) -> MarketCalendar:
    """Build a custom calendar from module configuration."""
    code = str(cfg.get("code", "")).strip().upper()
    if not code:
        raise CalendarError("calendar config requires 'code'")
    weekend = tuple(int(w) for w in (cfg.get("weekend") or (5, 6)))
    if not all(0 <= w <= 6 for w in weekend):
        raise CalendarError("weekend days must be 0..6",
                            context={"weekend": list(weekend)})
    holidays: set[date] = set()
    for h in (cfg.get("holidays") or ()):
        holidays.add(date.fromisoformat(str(h)))
    sessions_raw: Sequence[Sequence[str]] = cfg.get("sessions") or ()  # type: ignore[assignment]
    sessions = tuple((str(a), str(b)) for a, b in sessions_raw)
    return MarketCalendar(
        code=code, name=str(cfg.get("name", "")),
        timezone=str(cfg.get("timezone", "UTC")),
        weekend=weekend, holidays=frozenset(holidays),
        sessions=sessions,
    )
