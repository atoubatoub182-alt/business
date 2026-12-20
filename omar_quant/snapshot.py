"""Dataset snapshots — deterministic, provenance-carrying input
selection for every experiment.

A snapshot records: providers, interval, range, instruments, bar
count, per-instrument gaps/conflicts/quality, currencies, and a
content hash over the ordered rows. Loading re-queries and
**verifies** the hash, so a backtest can never silently run on
different data than the one it recorded. Missing observations are
warnings — never fabricated rows.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from omar_quant.errors import BoundsError, SnapshotError
from omar_quant.types import INTERVALS, SnapshotRef
from omar_quant.store import QuantStore, loads

MAX_SNAPSHOT_BARS = 100_000
PAGE = 500


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DatasetSnapshotService:
    """Create/verify dataset snapshots over ``market.bars``."""

    def __init__(self, bars: Any, store: QuantStore, *,
                 quality: Any = None, availability: Any = None,
                 actions: Any = None) -> None:
        self._bars = bars
        self._store = store
        self._quality = quality
        self._availability = availability
        self._actions = actions

    # ---------------------------------------------------------- create
    def create(self, instruments: Sequence[str], *, interval: str,
               start: str, end: str,
               verify_availability: bool = True
               ) -> SnapshotRef:
        instruments = tuple(dict.fromkeys(str(i) for i in instruments))
        if not instruments:
            raise SnapshotError("snapshot needs at least one instrument")
        if interval not in INTERVALS:
            raise SnapshotError(
                f"unknown interval {interval!r}",
                context={"allowed": list(INTERVALS)})
        if not start or not end or start >= end:
            raise SnapshotError(
                "start must be strictly before end",
                context={"start": start, "end": end})
        if len(instruments) > 100:
            raise BoundsError(
                "snapshot universe exceeds 100 instruments")

        warnings: list[str] = []
        detail: dict[str, Any] = {}
        all_rows: list[tuple[str, str, float, float, float, float,
                             float]] = []
        providers: set[str] = set()
        currencies: set[str] = set()
        missing: list[str] = []
        total = 0

        for inst in instruments:
            rows = self._fetch(inst, interval, start, end)
            total += len(rows)
            if total > MAX_SNAPSHOT_BARS:
                raise BoundsError(
                    f"snapshot exceeds {MAX_SNAPSHOT_BARS} bars",
                    context={"bars_so_far": total})
            if not rows:
                missing.append(inst)
                warnings.append(
                    f"no bars for {inst} in window — excluded from "
                    "content, NOT fabricated")
                continue
            for b in rows:
                providers.add(b.provider_id or "")
                if b.currency:
                    currencies.add(b.currency)
                all_rows.append((inst, b.ts, b.open, b.high, b.low,
                                 b.close, b.volume))
            inst_detail: dict[str, Any] = {
                "bars": len(rows),
                "first": rows[0].ts, "last": rows[-1].ts,
            }
            # gaps (calendar-aware when finance present)
            try:
                gaps = self._bars.gaps(inst, interval=interval,
                                       start=start, end=end)
                inst_detail["gaps"] = len(gaps)
                if gaps:
                    warnings.append(
                        f"{inst}: {len(gaps)} gap(s) in window")
            except Exception:  # calendar unavailable → step-walk gap
                pass
            # open conflicts = mixed observations still unresolved
            try:
                conf = self._bars.open_conflicts(
                    inst, interval=interval)
                inst_detail["open_conflicts"] = len(conf)
                if conf:
                    warnings.append(
                        f"{inst}: {len(conf)} open conflict(s) "
                        "(existing value kept)")
            except Exception:
                pass
            if self._quality is not None:
                try:
                    rep = self._quality.assess(
                        inst, interval=interval, start=start,
                        end=end, persist=False)
                    inst_detail["quality"] = rep.to_dict()
                except Exception as exc:
                    warnings.append(
                        f"{inst}: quality assessment failed "
                        f"({type(exc).__name__})")
            if verify_availability and self._availability is not None:
                try:
                    rep = self._availability.status(
                        inst, interval=interval,
                        window_start=start, window_end=end)
                    inst_detail["availability"] = rep.to_dict()
                    st = inst_detail["availability"].get("status", "")
                    if st in ("missing", "unavailable"):
                        warnings.append(
                            f"{inst}: availability={st}")
                except Exception:
                    pass
            detail[inst] = inst_detail

        if not all_rows:
            raise SnapshotError(
                "snapshot contains no observations — refusing to "
                "create an empty input set",
                context={"instruments": list(instruments),
                         "missing": missing})
        providers.discard("")
        if len(currencies) > 1:
            warnings.append(
                f"mixed currencies in snapshot: "
                f"{sorted(currencies)} — conversion is NOT applied")
        if missing:
            warnings.append(
                f"instruments without data: {missing}")

        all_rows.sort(key=lambda r: (r[0], r[1]))
        h = hashlib.sha256()
        for r in all_rows:
            h.update(
                f"{r[0]}|{r[1]}|{r[2]:.10g}|{r[3]:.10g}|{r[4]:.10g}|"
                f"{r[5]:.10g}|{r[6]:.10g}\n".encode())
        content_hash = h.hexdigest()

        snap_id = "snap-" + hashlib.sha256(
            f"{sorted(instruments)}|{interval}|{start}|{end}|"
            f"{content_hash}".encode()).hexdigest()[:16]
        ref = SnapshotRef(
            snapshot_id=snap_id, created_at=_now(),
            instruments=instruments, interval=interval,
            start=start, end=end, content_hash=content_hash,
            providers=tuple(sorted(providers)),
            currencies=tuple(sorted(currencies)),
            bar_count=len(all_rows),
            warnings=tuple(dict.fromkeys(warnings)),
        )
        row = {
            "namespace": "quant",
            "snapshot_id": snap_id,
            "created_at": ref.created_at,
            "interval": interval, "start": start, "end": end,
            "instruments_json": _j(list(instruments)),
            "content_hash": content_hash,
            "providers_json": _j(sorted(providers)),
            "currencies_json": _j(sorted(currencies)),
            "bar_count": len(all_rows),
            "warnings_json": _j(ref.warnings),
            "detail_json": _j(detail),
            "version": 1,
        }
        existing = self._store.get_snapshot(snap_id)
        if existing is None:
            self._store.put_snapshot(row)
        return ref

    # ------------------------------------------------------------- load
    def get(self, snapshot_id: str) -> SnapshotRef | None:
        row = self._store.get_snapshot(snapshot_id)
        return self._to_ref(row) if row else None

    def load(self, snapshot: SnapshotRef | str, *,
             verify: bool = True) -> dict[str, list[Any]]:
        """Re-query bars for the snapshot's exact selection.

        With ``verify=True`` (default) the recomputed content hash
        must equal the recorded one — otherwise the underlying data
        changed since the snapshot and the caller must not proceed
        silently.
        """
        if isinstance(snapshot, str):
            ref = self.get(snapshot)
            if ref is None:
                raise SnapshotError(
                    f"snapshot {snapshot!r} not found")
        else:
            ref = snapshot
        out: dict[str, list[Any]] = {}
        total = 0
        for inst in ref.instruments:
            rows = self._fetch(inst, ref.interval, ref.start, ref.end)
            out[inst] = rows
            total += len(rows)
        if total > MAX_SNAPSHOT_BARS:
            raise BoundsError("snapshot load exceeds bar bound")
        if verify:
            computed = _hash_rows(out)
            if computed != ref.content_hash:
                raise SnapshotError(
                    "dataset changed since snapshot was taken "
                    "(corrections/new bars) — refusing to replay on "
                    "different data",
                    context={"expected": ref.content_hash[:16],
                             "computed": computed[:16]})
        return out

    # ---------------------------------------------------------- helpers
    def _fetch(self, instrument_id: str, interval: str,
               start: str, end: str) -> list[Any]:
        out: list[Any] = []
        offset = 0
        while True:
            chunk = self._bars.get_range(
                instrument_id, interval=interval, start=start,
                end=end, limit=PAGE, offset=offset, ascending=True)
            out.extend(chunk)
            if len(chunk) < PAGE:
                return out
            offset += PAGE
            if offset > MAX_SNAPSHOT_BARS:
                raise BoundsError(
                    "pagination exceeded snapshot bar bound")

    @staticmethod
    def _to_ref(row: Mapping[str, Any]) -> SnapshotRef:
        return SnapshotRef.from_dict({
            "snapshot_id": row["snapshot_id"],
            "created_at": row.get("created_at", ""),
            "instruments": loads(row.get("instruments_json", ""),
                                 []),
            "interval": row.get("interval", ""),
            "start": row.get("start", ""),
            "end": row.get("end", ""),
            "content_hash": row.get("content_hash", ""),
            "providers": loads(row.get("providers_json", ""), []),
            "currencies": loads(row.get("currencies_json", ""), []),
            "bar_count": int(row.get("bar_count", 0)),
            "warnings": loads(row.get("warnings_json", ""), []),
        })

    def detail(self, snapshot_id: str) -> dict[str, Any]:
        row = self._store.get_snapshot(snapshot_id)
        if row is None:
            raise SnapshotError(f"snapshot {snapshot_id!r} not found")
        return loads(row.get("detail_json", ""), {})


def _hash_rows(by_inst: Mapping[str, Sequence[Any]]) -> str:
    rows: list[tuple[str, str, float, float, float, float, float]] = []
    for inst, bars in by_inst.items():
        for b in bars:
            rows.append((inst, b.ts, b.open, b.high, b.low, b.close,
                         b.volume))
    rows.sort(key=lambda r: (r[0], r[1]))
    h = hashlib.sha256()
    for r in rows:
        h.update(
            f"{r[0]}|{r[1]}|{r[2]:.10g}|{r[3]:.10g}|{r[4]:.10g}|"
            f"{r[5]:.10g}|{r[6]:.10g}\n".encode())
    return h.hexdigest()


def _j(v: Any) -> str:
    import json
    return json.dumps(v, sort_keys=True)
