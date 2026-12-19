"""BarService — normalized OHLCV storage with provenance.

Ingest pipeline: normalize → validate → raw preserve → dedup /
conflict accounting → persist → series-meta refresh. Conflicting
observations keep the EXISTING value and open a conflict row; an
explicit :meth:`correct_bar` (operator action) applies a change and
marks both bar and conflict.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from omar_data.types import FilterOp, FilterSpec, SortSpec

from omar_finance.errors import BarValidationError

from .normalize import (
    bar_id,
    detect_gaps,
    normalize_bar,
    parse_timestamp,
    bars_equal,
)
from .store import MarketStore
from .types import Bar, IngestReport, ObservationFlag


def _epoch(iso: str) -> int:
    try:
        return int(datetime.fromisoformat(
            iso.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def _row_to_bar(row: Mapping[str, Any]) -> Bar:
    return Bar(
        instrument_id=row["instrument_id"],
        interval=row["interval"], ts=row["ts"],
        open=float(row["open"]), high=float(row["high"]),
        low=float(row["low"]), close=float(row["close"]),
        volume=float(row.get("volume") or 0),
        currency=row.get("currency") or "",
        provider_id=row.get("provider_id") or "",
        source_ref=row.get("source_ref") or "",
        fetched_at=row.get("fetched_at") or "",
        flags=tuple(MarketStore.loads(row.get("flags_json"), [])),
    )


class BarService:
    """Persistent bar storage + range/latest/reconstruct queries."""

    def __init__(self, store: MarketStore, *,
                 calendar_fn: Callable[[str], Any] | None = None,
                 emit: Callable[[str, Mapping[str, Any]], None] | None =
                 None) -> None:
        self._store = store
        self._calendar_fn = calendar_fn     # instrument_id → MarketCalendar
        self._emit_fn = emit
        self._lock = threading.RLock()

    def _emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        if self._emit_fn is None:
            return
        try:
            self._emit_fn(topic, payload)
        except Exception:                     # noqa: BLE001
            pass

    # -- ingest -----------------------------------------------------------
    def ingest(self, instrument_id: str, records: Sequence[Mapping[str, Any]],
               *, interval: str = "1d", currency: str = "",
               provider_id: str = "", source_ref: str = "",
               fetched_at: str = "") -> IngestReport:
        """Normalize + persist a batch of provider-style records."""
        if not instrument_id:
            raise BarValidationError("instrument_id required")
        now = fetched_at or datetime.now(timezone.utc).isoformat(
            timespec="seconds")
        inserted = dups = conflicts = raw_saved = 0
        invalid: list[str] = []
        received = len(records)
        for raw in records:
            # 1) raw payload preserved BEFORE any normalization
            try:
                ts_hint, _ = parse_timestamp(
                    next((raw[k] for k in
                          ("ts", "timestamp", "time", "date", "Date")
                          if k in raw and raw[k] not in (None, "")),
                         None) or "",
                    interval=interval)
            except BarValidationError:
                ts_hint = ""
            import hashlib as _hl
            payload_json = self._store.dumps(dict(raw))
            obs_id = ("obs-" + _hl.sha256(
                f"{instrument_id}|{interval}|{provider_id}|"
                f"{payload_json}".encode()).hexdigest()[:40])
            try:
                self._store.insert_raw({
                    "obs_id": obs_id,
                    "instrument_id": instrument_id,
                    "interval": interval,
                    "ts": ts_hint, "provider_id": provider_id,
                    "payload_json": payload_json,
                    "source_json": self._store.dumps({
                        "provider_id": provider_id,
                        "source_ref": source_ref,
                        "received_at": now}),
                    "received_at": now,
                })
                raw_saved += 1
            except Exception:                 # noqa: BLE001 — dup raw
                pass
            # 2) normalize + validate
            try:
                bar = normalize_bar(
                    raw, instrument_id=instrument_id, interval=interval,
                    currency=currency, provider_id=provider_id,
                    source_ref=source_ref, fetched_at=now)
            except BarValidationError as exc:
                invalid.append(str(exc)[:200])
                continue
            # 3) dedup / conflict
            with self._lock:
                existing_row = self._store.get_bar(bar.bar_id)
                if existing_row is None:
                    self._store.insert_bar(self._bar_row(bar, now))
                    inserted += 1
                    continue
                existing = _row_to_bar(existing_row)
                if bars_equal(existing, bar):
                    dups += 1
                    continue
                # conflicting observation — keep existing, record it
                import hashlib as _hl2
                cf_seed = (f"{bar.bar_id}|{bar.close}|{bar.volume}|"
                           f"{bar.high}|{bar.low}|{bar.open}|"
                           f"{bar.provider_id}")
                self._store.insert_conflict({
                    "conflict_id": "cf-" + _hl2.sha256(
                        cf_seed.encode()).hexdigest()[:36],
                    "instrument_id": instrument_id,
                    "interval": interval, "ts": bar.ts,
                    "field": _first_diff(existing, bar),
                    "existing_value": str(existing.close),
                    "incoming_value": str(bar.close),
                    "existing_provider": existing.provider_id,
                    "incoming_provider": bar.provider_id,
                    "detected_at": now, "resolution": "open",
                })
                conflicts += 1
        if inserted:
            self._refresh_series(instrument_id, interval)
            self._emit("market.bars.ingested", {
                "instrument_id": instrument_id, "interval": interval,
                "inserted": inserted, "conflicts": conflicts})
        return IngestReport(
            instrument_id=instrument_id, interval=interval,
            received=received, inserted=inserted,
            duplicates_identical=dups, conflicts=conflicts,
            invalid=tuple(invalid), raw_saved=raw_saved)

    def ingest_provider_result(self, instrument_id: str, result: Any, *,
                               interval: str = "1d", currency: str = ""
                               ) -> IngestReport:
        """Adapter for ``omar_acquire.ProviderResult`` (records carry
        ``payload`` dicts; source metadata is attached to provenance)."""
        source = getattr(result, "source", None)
        provider_id = getattr(source, "provider_id", "") or ""
        source_ref = getattr(source, "source_ref", "") or ""
        fetched_at = getattr(source, "retrieved_at", "") or ""
        records = [r.payload if hasattr(r, "payload") else dict(r)
                   for r in getattr(result, "records", ())]
        return self.ingest(
            instrument_id, records, interval=interval,
            currency=currency, provider_id=provider_id,
            source_ref=source_ref, fetched_at=fetched_at)

    @staticmethod
    def _bar_row(bar: Bar, now: str) -> dict[str, Any]:
        return {
            "bar_id": bar.bar_id, "instrument_id": bar.instrument_id,
            "interval": bar.interval, "ts": bar.ts,
            "ts_epoch": _epoch(bar.ts),
            "open": bar.open, "high": bar.high, "low": bar.low,
            "close": bar.close, "volume": bar.volume,
            "currency": bar.currency, "provider_id": bar.provider_id,
            "source_ref": bar.source_ref, "fetched_at": bar.fetched_at,
            "flags_json": MarketStore.dumps(list(bar.flags)),
            "created_at": now, "updated_at": now, "version": 1,
        }

    def _refresh_series(self, instrument_id: str,
                        interval: str) -> None:
        with self._lock:
            rows = self._store.list_bars(filters=[
                FilterSpec("instrument_id", value=instrument_id),
                FilterSpec("interval", value=interval)],
                sorts=[SortSpec("ts")], limit=self._store.MAX_PAGE)
            if not rows:
                return
            providers = sorted({r.get("provider_id") or ""
                                for r in rows if r.get("provider_id")})
            currencies = sorted({r.get("currency") or ""
                                 for r in rows if r.get("currency")})
            self._store.upsert_series({
                "series_id": f"{instrument_id}|{interval}",
                "instrument_id": instrument_id, "interval": interval,
                "first_ts": rows[0]["ts"], "last_ts": rows[-1]["ts"],
                "bar_count": len(rows),
                "providers_json": self._store.dumps(providers),
                "currency": currencies[0] if currencies else "",
                "updated_at": datetime.now(timezone.utc).isoformat(
                    timespec="seconds"),
            })

    # -- queries ----------------------------------------------------------
    def get_range(self, instrument_id: str, *, interval: str = "1d",
                  start: str = "", end: str = "", limit: int = 500,
                  offset: int = 0, ascending: bool = True
                  ) -> list[Bar]:
        """Range query with pagination (bounded by MAX_PAGE)."""
        filters = [
            FilterSpec("instrument_id", value=instrument_id),
            FilterSpec("interval", value=interval),
        ]
        if start:
            filters.append(FilterSpec("ts", op=FilterOp.GTE, value=start))
        if end:
            filters.append(FilterSpec("ts", op=FilterOp.LTE, value=end))
        rows = self._store.list_bars(
            filters=filters,
            sorts=[SortSpec("ts", descending=not ascending)],
            limit=limit, offset=offset)
        return [_row_to_bar(r) for r in rows]

    def latest(self, instrument_id: str, *, interval: str = "1d"
               ) -> Bar | None:
        rows = self._store.list_bars(filters=[
            FilterSpec("instrument_id", value=instrument_id),
            FilterSpec("interval", value=interval)],
            sorts=[SortSpec("ts", descending=True)], limit=1)
        return _row_to_bar(rows[0]) if rows else None

    def closes(self, instrument_id: str, *, interval: str = "1d",
               limit: int = 500, end: str = "") -> list[tuple[str, float]]:
        bars = self.get_range(instrument_id, interval=interval, end=end,
                              limit=limit, ascending=True)
        return [(b.ts, b.close) for b in bars]

    def series_meta(self, instrument_id: str, *, interval: str = "1d"
                    ) -> dict[str, Any] | None:
        return self._store.get_series(f"{instrument_id}|{interval}")

    def count(self, instrument_id: str, *, interval: str = "1d") -> int:
        return self._store.count_bars(filters=[
            FilterSpec("instrument_id", value=instrument_id),
            FilterSpec("interval", value=interval)])

    def as_of(self, instrument_id: str, when: str, *,
              interval: str = "1d", limit: int = 500) -> list[Bar]:
        """Time Machine: only bars with ts <= when (no look-ahead)."""
        return self.get_range(instrument_id, interval=interval,
                              end=when, limit=limit, ascending=True)

    # -- corrections ------------------------------------------------------
    def correct_bar(self, bar_id_: str, *, open: float | None = None,
                    high: float | None = None, low: float | None = None,
                    close: float | None = None, volume: float | None = None,
                    reason: str = "", actor: str = "api") -> Bar:
        """Operator-driven correction (audited via flags + version)."""
        with self._lock:
            row = self._store.get_bar(bar_id_)
            if row is None:
                raise BarValidationError(
                    "bar not found", context={"bar_id": bar_id_[:40]})
            changes: dict[str, Any] = {}
            for name, val in (("open", open), ("high", high),
                              ("low", low), ("close", close),
                              ("volume", volume)):
                if val is not None:
                    if val <= 0 and name != "volume":
                        raise BarValidationError(
                            f"{name} must be > 0", context={"field": name})
                    changes[name] = float(val)
            if not changes:
                return _row_to_bar(row)
            flags = list(MarketStore.loads(row.get("flags_json"), []))
            if ObservationFlag.CORRECTED.value not in flags:
                flags.append(ObservationFlag.CORRECTED.value)
            changes["flags_json"] = self._store.dumps(flags)
            changes["updated_at"] = datetime.now(
                timezone.utc).isoformat(timespec="seconds")
            saved = self._store.update_bar(
                bar_id_, changes,
                expected_version=int(row.get("version") or 1))
            # close any open conflicts for this bar
            for cf in self._store.list_conflicts(filters=[
                    FilterSpec("instrument_id",
                               value=row["instrument_id"]),
                    FilterSpec("ts", value=row["ts"]),
                    FilterSpec("resolution", value="open")]):
                self._store.resolve_conflict(
                    cf["conflict_id"], f"corrected:{reason or 'manual'}")
            self._emit("market.bar.corrected", {
                "bar_id": bar_id_, "changed": sorted(changes),
                "reason": reason, "actor": actor})
            return _row_to_bar(saved)

    # -- gaps -------------------------------------------------------------
    def gaps(self, instrument_id: str, *, interval: str = "1d",
             start: str, end: str, use_calendar: bool = True
             ) -> list[str]:
        """Missing expected bar timestamps in a window.

        With a market calendar (via finance), weekend/holiday
        timestamps are NOT gaps; without one, plain step walk."""
        from .normalize import window_bounds
        start, end = window_bounds(start, end)
        bars = self.get_range(instrument_id, interval=interval,
                              start=start, end=end,
                              limit=self._store.MAX_PAGE)
        have = {b.ts for b in bars}
        if not use_calendar or self._calendar_fn is None:
            return detect_gaps(sorted(have), interval=interval,
                               start=start, end=end)
        try:
            cal = self._calendar_fn(instrument_id)
        except Exception:                     # noqa: BLE001 — fallback
            return detect_gaps(sorted(have), interval=interval,
                               start=start, end=end)
        if cal is None or interval not in ("1d", "1w"):
            return detect_gaps(sorted(have), interval=interval,
                               start=start, end=end)
        from datetime import date, timedelta
        s = date.fromisoformat(start[:10])
        e = date.fromisoformat(end[:10])
        missing: list[str] = []
        cur = s
        guard = 0
        while cur <= e and guard < 5000:
            if cal.is_trading_day(cur):
                iso = f"{cur.isoformat()}T00:00:00+00:00"
                if iso not in have:
                    missing.append(iso)
            cur += timedelta(days=1)
            guard += 1
        return missing

    def open_conflicts(self, instrument_id: str, *, interval: str = ""
                       ) -> list[dict[str, Any]]:
        filters = [FilterSpec("instrument_id", value=instrument_id),
                   FilterSpec("resolution", value="open")]
        if interval:
            filters.append(FilterSpec("interval", value=interval))
        return self._store.list_conflicts(filters=filters)

    def raw_observations(self, instrument_id: str, *, ts: str = "",
                         limit: int = 50) -> list[dict[str, Any]]:
        filters = [FilterSpec("instrument_id", value=instrument_id)]
        if ts:
            filters.append(FilterSpec("ts", value=ts))
        return self._store.list_raw(filters=filters, limit=limit)


def _first_diff(a: Bar, b: Bar) -> str:
    for f in ("open", "high", "low", "close", "volume"):
        if getattr(a, f) != getattr(b, f):
            return f
    return "unknown"
