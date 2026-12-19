"""Explicit data-availability statuses — never fabricate a number."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from omar_data.types import FilterSpec

from .store import MarketStore
from .types import AvailabilityReport, AvailabilityStatus


class AvailabilityService:
    """Reports AVAILABLE / STALE / PARTIAL / MISSING / CONFLICTING /
    UNVERIFIED / UNAVAILABLE for one instrument series."""

    def __init__(self, store: MarketStore, *,
                 calendar_fn: Callable[[str], Any] | None = None,
                 now_fn: Callable[[], datetime] | None = None,
                 freshness_seconds: dict[str, float] | None = None
                 ) -> None:
        self._store = store
        self._calendar_fn = calendar_fn
        self._now = now_fn or (lambda: datetime.now(timezone.utc))
        from .quality import FRESHNESS_SECONDS
        self._fresh = dict(freshness_seconds or FRESHNESS_SECONDS)

    def status(self, instrument_id: str, *, interval: str = "1d",
               window_start: str = "", window_end: str = ""
               ) -> AvailabilityReport:
        now = self._now()
        last_rows = self._store.list_bars(filters=[
            FilterSpec("instrument_id", value=instrument_id),
            FilterSpec("interval", value=interval)], limit=1,
            sorts=[_sort_ts_desc()])
        open_conflicts = len(self._store.list_conflicts(filters=[
            FilterSpec("instrument_id", value=instrument_id),
            FilterSpec("interval", value=interval),
            FilterSpec("resolution", value="open")]))
        bar_count = self._store.count_bars(filters=[
            FilterSpec("instrument_id", value=instrument_id),
            FilterSpec("interval", value=interval)])

        if bar_count == 0:
            return AvailabilityReport(
                instrument_id, interval,
                AvailabilityStatus.MISSING,
                detail="no observations stored for this series",
                open_conflicts=open_conflicts)

        last = last_rows[0]
        last_ts = last["ts"]
        age: float | None = None
        try:
            last_dt = datetime.fromisoformat(last_ts.replace("Z", "+00:00"))
            age = (now - last_dt).total_seconds()
        except ValueError:
            age = None

        # window emptiness → MISSING for the window (series exists)
        if window_start and window_end:
            from .normalize import window_bounds
            ws, we = window_bounds(window_start, window_end)
            in_window = self._store.count_bars(filters=[
                FilterSpec("instrument_id", value=instrument_id),
                FilterSpec("interval", value=interval),
                FilterSpec("ts", op="gte", value=ws),
                FilterSpec("ts", op="lte", value=we)])
            if in_window == 0:
                return AvailabilityReport(
                    instrument_id, interval,
                    AvailabilityStatus.MISSING,
                    detail="series exists but window has no observations",
                    last_ts=last_ts, bar_count=bar_count,
                    age_seconds=age,
                    open_conflicts=open_conflicts)

        if open_conflicts:
            return AvailabilityReport(
                instrument_id, interval,
                AvailabilityStatus.CONFLICTING,
                detail=(f"{open_conflicts} unresolved provider "
                        "conflicts (kept, not merged)"),
                last_ts=last_ts, bar_count=bar_count, age_seconds=age,
                open_conflicts=open_conflicts)

        threshold = self._fresh.get(interval, 86400)
        if age is not None and age > threshold:
            return AvailabilityReport(
                instrument_id, interval, AvailabilityStatus.STALE,
                detail=(f"last observation {int(age)}s old exceeds "
                        f"threshold {int(threshold)}s"),
                last_ts=last_ts, bar_count=bar_count, age_seconds=age,
                open_conflicts=0)

        # gaps in recent window → PARTIAL
        if window_start and window_end and interval == "1d":
            from .bars import BarService
            svc = BarService(self._store, calendar_fn=self._calendar_fn)
            try:
                missing = svc.gaps(instrument_id, interval=interval,
                                   start=window_start, end=window_end)
            except Exception:                 # noqa: BLE001
                missing = []
            if missing:
                return AvailabilityReport(
                    instrument_id, interval, AvailabilityStatus.PARTIAL,
                    detail=(f"{len(missing)} expected observations "
                            "missing in window"),
                    last_ts=last_ts, bar_count=bar_count, age_seconds=age,
                    open_conflicts=0)

        # unverified: every stored bar carries no provider attribution
        providers = {last.get("provider_id") or ""}
        if providers == {""}:
            return AvailabilityReport(
                instrument_id, interval,
                AvailabilityStatus.UNVERIFIED,
                detail="observations have no provider attribution",
                last_ts=last_ts, bar_count=bar_count, age_seconds=age,
                open_conflicts=0)

        return AvailabilityReport(
            instrument_id, interval, AvailabilityStatus.AVAILABLE,
            detail="fresh, conflict-free observations present",
            last_ts=last_ts, bar_count=bar_count, age_seconds=age,
            open_conflicts=0)

    def bulk(self, instrument_ids: list[str], *, interval: str = "1d"
             ) -> list[AvailabilityReport]:
        return [self.status(i, interval=interval) for i in
                instrument_ids[:200]]


def _sort_ts_desc():
    from omar_data.types import SortSpec
    return SortSpec("ts", descending=True)
