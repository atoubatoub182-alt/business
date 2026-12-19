"""Measurable market-data quality — completeness, freshness,
consistency, continuity, cross-source agreement.

Passing basic validation is never called 'accurate': every score
carries notes explaining exactly what was (and was not) checked.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from omar_data.types import FilterSpec

from .store import MarketStore
from .types import QualityReport

#: freshness thresholds per interval (seconds since last bar)
FRESHNESS_SECONDS: dict[str, float] = {
    "1m": 300, "5m": 900, "15m": 1800, "1h": 14400,
    "1d": 5 * 86400, "1w": 21 * 86400, "1mo": 70 * 86400,
}


class QualityService:
    def __init__(self, store: MarketStore, *,
                 calendar_fn: Callable[[str], Any] | None = None,
                 now_fn: Callable[[], datetime] | None = None) -> None:
        self._store = store
        self._calendar_fn = calendar_fn
        self._now = now_fn or (lambda: datetime.now(timezone.utc))

    def assess(self, instrument_id: str, *, interval: str = "1d",
               start: str = "", end: str = "",
               persist: bool = True) -> QualityReport:
        """Compute quality dimensions over a window (default: full
        series coverage)."""
        now = self._now()
        from .normalize import window_bounds
        start, end = window_bounds(start, end)
        filters = [
            FilterSpec("instrument_id", value=instrument_id),
            FilterSpec("interval", value=interval),
        ]
        if start:
            filters.append(FilterSpec("ts", value=start, op="gte"))
        if end:
            filters.append(FilterSpec("ts", value=end, op="lte"))
        rows = self._store.list_bars(
            filters=filters, limit=self._store.MAX_PAGE)
        notes: list[str] = []
        conflicts = self._store.list_conflicts(filters=[
            FilterSpec("instrument_id", value=instrument_id),
            FilterSpec("interval", value=interval),
            FilterSpec("resolution", value="open")])
        if start and end:
            w_start, w_end = start, end
        elif rows:
            w_start, w_end = rows[0]["ts"], rows[-1]["ts"]
        else:
            w_start = w_end = now.isoformat(timespec="seconds")

        # ---- completeness: expected trading days vs actual ----
        expected = 0
        if rows and interval in ("1d", "1w") and start and end:
            expected = self._expected_bars(instrument_id, interval,
                                           start, end, notes)
        elif rows:
            expected = len(rows)   # no window → coverage of what exists
        actual = len(rows)
        completeness = (round(actual / expected, 4)
                        if expected else (1.0 if actual else 0.0))
        if expected and actual < expected:
            notes.append(
                f"completeness: {actual}/{expected} expected bars "
                f"present in window")

        # ---- freshness ----
        threshold = FRESHNESS_SECONDS.get(interval, 86400)
        freshness = 1.0
        if rows:
            last = rows[-1]["ts"]
            try:
                last_dt = datetime.fromisoformat(
                    last.replace("Z", "+00:00"))
                age = (now - last_dt).total_seconds()
                freshness = round(max(0.0, min(
                    1.0, 1.0 - (age - threshold) / max(threshold, 1.0)
                    if age > threshold else 1.0)), 4)
                if age > threshold:
                    notes.append(
                        f"freshness: last bar {int(age)}s old exceeds "
                        f"threshold {int(threshold)}s")
            except ValueError:
                freshness = 0.0
                notes.append("freshness: last bar timestamp unparseable")
        else:
            freshness = 0.0
            notes.append("freshness: no bars in window")

        # ---- consistency: OHLC rules over stored rows ----
        violations = 0
        for r in rows:
            o, h = float(r["open"]), float(r["high"])
            l_, c = float(r["low"]), float(r["close"])
            if (h < max(o, c) or l_ > min(o, c) or h < l_
                    or min(o, h, l_, c) <= 0
                    or float(r.get("volume") or 0) < 0):
                violations += 1
        consistency = (round(1.0 - violations / actual, 4)
                       if actual else 1.0)
        if violations:
            notes.append(
                f"consistency: {violations} stored bars violate OHLC/volume rules")
        if any(MarketStore.loads(r.get("flags_json"), []) for r in rows):
            flagged = sum(1 for r in rows
                          if "ohlc_adjusted" in MarketStore.loads(
                              r.get("flags_json"), []))
            if flagged:
                notes.append(
                    f"consistency: {flagged} bars carry ohlc_adjusted "
                    "repair flags (envelope widened, prices unchanged)")

        # ---- continuity: gaps vs calendar ----
        continuity = 1.0
        gap_list: list[str] = []
        if rows and start and end and interval in ("1d", "1w"):
            from .bars import BarService  # local import (no cycle)
            svc = BarService(self._store, calendar_fn=self._calendar_fn)
            gap_list = svc.gaps(instrument_id, interval=interval,
                                start=start, end=end)
            if expected:
                continuity = round(max(
                    0.0, 1.0 - len(gap_list) / max(expected, 1)), 4)
            if gap_list:
                notes.append(
                    f"continuity: {len(gap_list)} missing expected bars "
                    f"(first: {gap_list[0]})")

        # ---- cross-source agreement ----
        agreement: float | None = None
        raws = self._store.list_raw(filters=[
            FilterSpec("instrument_id", value=instrument_id),
            FilterSpec("interval", value=interval)], limit=200)
        providers = sorted({(MarketStore.loads(r.get("source_json"), {})
                             or {}).get("provider_id", "")
                            for r in raws} - {""})
        if len(providers) >= 2:
            agreement = (1.0 if not conflicts else
                         round(1.0 / (1 + len(conflicts)), 4))
            notes.append(
                f"cross-source: {len(providers)} providers observed; "
                f"{len(conflicts)} open conflicts "
                f"({'none' if not conflicts else 'disagreements kept, not merged'})")
        elif conflicts:
            agreement = round(1.0 / (1 + len(conflicts)), 4)
            notes.append(
                f"cross-source: single provider but {len(conflicts)} "
                "conflicting observations recorded")
        else:
            notes.append(
                "cross-source: only one source observed — agreement "
                "cannot be measured (not claimed)")

        if not rows:
            notes.append("no bars: quality is undefined, not zero-value")

        report = QualityReport(
            instrument_id=instrument_id, interval=interval,
            window_start=w_start, window_end=w_end,
            completeness=completeness, freshness=freshness,
            consistency=consistency, continuity=continuity,
            cross_source_agreement=agreement,
            expected_bars=expected, actual_bars=actual,
            ohlc_violations=violations,
            gaps=tuple(gap_list[:50]), conflicts=len(conflicts),
            notes=tuple(notes),
            computed_at=now.isoformat(timespec="seconds"))
        if persist:
            try:
                self._store.insert_quality({
                    "report_id": f"qr-{abs(hash(report.as_dict()['computed_at'] + instrument_id + interval)):x}"[:40],
                    "instrument_id": instrument_id,
                    "interval": interval,
                    "window_start": w_start, "window_end": w_end,
                    "scores_json": self._store.dumps(report.as_dict()),
                    "computed_at": report.computed_at,
                })
            except Exception:                 # noqa: BLE001 — observability
                pass
        return report

    def _expected_bars(self, instrument_id: str, interval: str,
                       start: str, end: str, notes: list[str]) -> int:
        cal = None
        if self._calendar_fn is not None:
            try:
                cal = self._calendar_fn(instrument_id)
            except Exception:                 # noqa: BLE001
                cal = None
        if cal is None:
            notes.append(
                "completeness: no market calendar — expected count "
                "uses naive day steps (weekends included)")
            from datetime import date
            try:
                s = date.fromisoformat(start[:10])
                e = date.fromisoformat(end[:10])
                return max(1, (e - s).days + 1)
            except ValueError:
                return 0
        from datetime import date, timedelta
        try:
            s = date.fromisoformat(start[:10])
            e = date.fromisoformat(end[:10])
        except ValueError:
            return 0
        n = 0
        cur = s
        while cur <= e and n < 5000:
            if cal.is_trading_day(cur):
                n += 1
            cur += timedelta(days=1)
        return n
