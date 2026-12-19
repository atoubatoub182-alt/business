"""Bar normalization & validation.

Rules (documented, deterministic):
* timestamps → UTC ISO-8601; intraday floors to the interval start;
* OHLC sanity: high ≥ max(open, close), low ≤ min(open, close),
  high ≥ low, all prices > 0, volume ≥ 0 — violations are REJECTED
  (or flagged when repairable: high/low widened with
  ``ohlc_adjusted`` flag, never silently);
* duplicates: identical content → dropped; different content →
  conflict recorded, EXISTING value kept (no silent replacement);
* raw provider payloads are always preserved before normalization.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from omar_finance.errors import BarValidationError

from .types import Bar, ObservationFlag

#: accepted interval → seconds (for flooring; unknown intervals pass
#: through un-floored with a flag)
INTERVAL_SECONDS: dict[str, int] = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "4h": 14400,
    "1d": 86400, "1w": 604800, "1mo": 2592000,
}

#: common provider field aliases → canonical
_TS_KEYS = ("ts", "timestamp", "time", "date", "datetime",
            "Date", "Timestamp", "t")
_O_KEYS = ("open", "o", "Open")
_H_KEYS = ("high", "h", "High")
_L_KEYS = ("low", "l", "Low")
_C_KEYS = ("close", "c", "Close", "price", "last", "Close Price")
_V_KEYS = ("volume", "v", "Volume", "vol")

_PRICE_QUANT = 8          # stored price precision (documented)


def bar_id(instrument_id: str, interval: str, ts: str) -> str:
    h = hashlib.sha256()
    h.update(f"{instrument_id}|{interval}|{ts}".encode())
    return "bar-" + h.hexdigest()[:32]


def parse_timestamp(value: Any, *, interval: str = "1d",
                    field_name: str = "ts") -> str:
    """Parse provider timestamps (ISO strings, epoch seconds/millis,
    date-only) → UTC ISO-8601. Interval-floor for intraday."""
    if value is None or value == "":
        raise BarValidationError(f"{field_name} missing",
                                 context={"field": field_name})
    dt: datetime | None = None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)):
        v = float(value)
        if v > 1e12:                       # epoch milliseconds
            v /= 1000.0
        if v < 0 or v > 4.1e9:
            raise BarValidationError(f"{field_name} out of range",
                                     context={"field": field_name,
                                              "value": str(value)[:24]})
        dt = datetime.fromtimestamp(v, tz=timezone.utc)
    elif isinstance(value, str):
        s = value.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        # date-only → midnight UTC
        try:
            dt = datetime.fromisoformat(s)
        except ValueError as exc:
            raise BarValidationError(
                f"{field_name} is not a parseable timestamp",
                context={"field": field_name,
                         "value": value[:40]}) from exc
    else:
        raise BarValidationError(f"{field_name} has unsupported type",
                                context={"type": type(value).__name__})
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    # floor to interval start (documented: no rounding forward)
    secs = INTERVAL_SECONDS.get(interval)
    flags: list[str] = []
    if secs and secs > 0 and (dt.minute or dt.second or dt.microsecond
                              or (secs >= 86400 and dt.hour)):
        epoch = int(dt.timestamp())
        floored = epoch - (epoch % secs)
        dt = datetime.fromtimestamp(floored, tz=timezone.utc)
        flags.append(ObservationFlag.TIMESTAMP_FLOORED.value)
    return dt.isoformat(timespec="seconds"), flags


def window_bounds(start: str, end: str) -> tuple[str, str]:
    """Normalize window bounds: bare dates become start-of-day /
    end-of-day so date-vs-datetime comparisons never drop the
    boundary day (lexicographic ISO pitfall)."""
    s = start
    e = end
    if s and len(s) == 10:
        s = s + "T00:00:00+00:00"
    if e and len(e) == 10:
        e = e + "T23:59:59+00:00"
    return s, e


def _pick(raw: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    for k in keys:
        if k in raw and raw[k] is not None:
            return raw[k]
    return None


def _num(value: Any, *, field: str, allow_zero: bool = True) -> float:
    if isinstance(value, bool) or value is None:
        raise BarValidationError(f"{field} missing",
                                 context={"field": field})
    try:
        f = float(value)
    except (TypeError, ValueError) as exc:
        raise BarValidationError(f"{field} is not numeric",
                                 context={"field": field,
                                          "value": str(value)[:24]}) from exc
    if f != f or f in (float("inf"), float("-inf")):
        raise BarValidationError(f"{field} is not finite",
                                 context={"field": field})
    if f < 0 or (f == 0 and not allow_zero):
        raise BarValidationError(f"{field} must be positive",
                                 context={"field": field,
                                          "value": str(f)})
    return f


def normalize_bar(raw: Mapping[str, Any], *, instrument_id: str,
                  interval: str = "1d", currency: str = "",
                  provider_id: str = "", source_ref: str = "",
                  fetched_at: str = "") -> Bar:
    """Map one provider payload to a validated Bar.

    Raises ``BarValidationError`` for unusable rows; repairs only the
    high/low envelope (flagged ``ohlc_adjusted``), never prices.
    """
    if not instrument_id:
        raise BarValidationError("instrument_id required")
    ts_raw = _pick(raw, _TS_KEYS)
    ts, ts_flags = parse_timestamp(ts_raw, interval=interval)
    o = _num(_pick(raw, _O_KEYS), field="open")
    h = _num(_pick(raw, _H_KEYS), field="high")
    l = _num(_pick(raw, _L_KEYS), field="low")
    c = _num(_pick(raw, _C_KEYS), field="close")
    v_raw = _pick(raw, _V_KEYS)
    if v_raw is None:
        v = 0.0
        v_flag = [ObservationFlag.VOLUME_ASSUMED_ZERO.value]
    else:
        v = _num(v_raw, field="volume")
        v_flag = []

    flags: list[str] = [*ts_flags, *v_flag]
    # price sanity
    for name, p in (("open", o), ("high", h), ("low", l), ("close", c)):
        if p <= 0:
            raise BarValidationError(f"{name} must be > 0",
                                     context={"field": name,
                                              "value": str(p)})
    if h < l:
        raise BarValidationError(
            "high < low",
            context={"high": str(h), "low": str(l), "ts": ts})
    # envelope: widen high/low to cover open/close (flagged repair)
    new_h, new_l = h, l
    if o > new_h or c > new_h:
        new_h = max(h, o, c)
        flags.append(ObservationFlag.OHLC_ADJUSTED.value)
    if o < new_l or c < new_l:
        new_l = min(l, o, c)
        flags.append(ObservationFlag.OHLC_ADJUSTED.value)
    if new_h < new_l:
        raise BarValidationError("inconsistent OHLC after repair",
                                 context={"ts": ts})

    cur = str(currency or "").upper()
    if not cur:
        flags.append(ObservationFlag.CURRENCY_ASSUMED.value)

    q = round  # documented: stored as REAL, quantized to 8 dp
    return Bar(
        instrument_id=instrument_id, interval=interval, ts=ts,
        open=q(o, _PRICE_QUANT), high=q(new_h, _PRICE_QUANT),
        low=q(new_l, _PRICE_QUANT), close=q(c, _PRICE_QUANT),
        volume=q(v, 4), currency=cur,
        provider_id=provider_id, source_ref=source_ref,
        fetched_at=fetched_at, flags=tuple(dict.fromkeys(flags)),
    )


def bars_equal(a: Bar, b: Bar, *, tol: float = 1e-9) -> bool:
    """Content identity for duplicate detection (provider/source
    metadata excluded — same observation, different fetch)."""
    return (a.instrument_id == b.instrument_id
            and a.interval == b.interval and a.ts == b.ts
            and abs(a.open - b.open) <= tol
            and abs(a.high - b.high) <= tol
            and abs(a.low - b.low) <= tol
            and abs(a.close - b.close) <= tol
            and abs(a.volume - b.volume) <= tol)


def detect_gaps(ts_list: list[str], *, interval: str,
                start: str, end: str) -> list[str]:
    """Missing instants inside [start, end] for calendar-less intervals.

    For daily+ bars this is a plain step walk; callers that have a
    market calendar should use :meth:`BarService.gaps_trading_days`
    (weekends/holidays excluded there)."""
    if interval not in INTERVAL_SECONDS or INTERVAL_SECONDS[interval] < 86400:
        return []                      # intraday gaps need session info
    secs = INTERVAL_SECONDS[interval]
    have = set(ts_list)
    try:
        s = datetime.fromisoformat(start.replace("Z", "+00:00"))
        e = datetime.fromisoformat(end.replace("Z", "+00:00"))
    except ValueError:
        return []
    if s.tzinfo is None:
        s = s.replace(tzinfo=timezone.utc)
    if e.tzinfo is None:
        e = e.replace(tzinfo=timezone.utc)
    out: list[str] = []
    cur = s
    guard = 0
    while cur <= e and guard < 5000:
        iso = cur.isoformat(timespec="seconds")
        if iso not in have:
            out.append(iso)
        cur += timedelta(seconds=secs)
        guard += 1
    return out
