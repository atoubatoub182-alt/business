"""Corporate actions — splits, dividends, and documented
back-adjustment of historical price series."""

from __future__ import annotations

import threading
import math
from datetime import datetime, timezone
from typing import Any, Sequence

from omar_data.types import FilterSpec

from omar_finance.errors import MarketDataError

from .store import MarketStore
from .types import ActionType, Bar, CorporateAction


class CorporateActionService:
    def __init__(self, store: MarketStore) -> None:
        self._store = store
        self._lock = threading.RLock()

    def record(self, instrument_id: str, action_type: ActionType | str,
               ex_date: str, *, ratio: float | None = None,
               amount: float | None = None, currency: str = "",
               description: str = "", provider_id: str = "",
               source_ref: str = "") -> CorporateAction:
        at = (action_type if isinstance(action_type, ActionType)
              else ActionType(str(action_type)))
        if not instrument_id or not ex_date:
            raise MarketDataError(
                "instrument_id and ex_date are required")
        if at in (ActionType.SPLIT, ActionType.REVERSE_SPLIT):
            if ratio is None or not math.isfinite(ratio) or ratio <= 0:
                raise MarketDataError(
                    "split requires a positive ratio",
                    context={"action_type": at.value})
        if at is ActionType.DIVIDEND and (amount is None or not math.isfinite(amount) or amount < 0):
            raise MarketDataError(
                "dividend requires a non-negative amount",
                context={"amount": str(amount)})
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        import hashlib as _hl
        action_id = "ca-" + _hl.sha256(
            f"{instrument_id}|{at.value}|{ex_date}|{ratio}|{amount}"
            .encode()).hexdigest()[:32]
        row = {
            "action_id": action_id,
            "instrument_id": instrument_id,
            "action_type": at.value, "ex_date": ex_date,
            "ratio": ratio, "amount": amount,
            "currency": currency.upper() if currency else "",
            "description": description[:500],
            "provider_id": provider_id, "source_ref": source_ref,
            "created_at": now,
        }
        with self._lock:
            try:
                saved = self._store.insert_action(row)
            except Exception:                 # noqa: BLE001 — idempotent
                existing = self.list(instrument_id)
                for e in existing:
                    if (e.action_type is at and e.ex_date == ex_date
                            and e.ratio == ratio and e.amount == amount):
                        return e
                raise MarketDataError(
                    "corporate action conflict (same id, different data)",
                    context={"action_id": row["action_id"][:40]}) from None
        return self._row(saved)

    def list(self, instrument_id: str, *,
             action_type: ActionType | str | None = None
             ) -> list[CorporateAction]:
        filters = [FilterSpec("instrument_id", value=instrument_id)]
        if action_type is not None:
            at = (action_type if isinstance(action_type, ActionType)
                  else ActionType(str(action_type)))
            filters.append(FilterSpec("action_type", value=at.value))
        rows = self._store.list_actions(filters=filters)
        return [self._row(r) for r in rows]

    def splits(self, instrument_id: str) -> list[CorporateAction]:
        return [a for a in self.list(instrument_id)
                if a.action_type in (ActionType.SPLIT,
                                     ActionType.REVERSE_SPLIT)]

    def adjust_prices(self, bars: Sequence[Bar], *,
                      instrument_id: str,
                      through: str = "") -> list[Bar]:
        """Back-adjust closes (and OHLC) for splits with ex_date
        AFTER each bar (standard backward adjustment).

        Methodology (documented, reproducible):
        factor(b) = Π (1/ratio) for splits with ex_date > b.ts
        adjusted = raw × factor. Dividends are NOT applied (price
        series only — total-return adjustment is explicitly out of
        scope here and reported as such)."""
        if any(b.instrument_id != instrument_id for b in bars):
            raise MarketDataError("bar instrument does not match adjustment instrument",
                                  context={"instrument_id": instrument_id})
        if any("split_adjusted" in b.flags for b in bars):
            raise MarketDataError(
                "cannot split-adjust already split-adjusted bars",
                context={"instrument_id": instrument_id,
                         "category": "duplicate_adjustment"})
        splits = [s for s in self.splits(instrument_id)
                  if s.ex_date and (not through or s.ex_date <= through)]
        if not splits:
            return list(bars)
        out: list[Bar] = []
        for b in bars:
            factor = 1.0
            for s in splits:
                if s.ex_date > b.ts and s.ratio:
                    factor *= (1.0 / float(s.ratio))
            if factor == 1.0:
                out.append(b)
                continue
            out.append(Bar(
                instrument_id=b.instrument_id, interval=b.interval,
                ts=b.ts,
                open=round(b.open * factor, 8),
                high=round(b.high * factor, 8),
                low=round(b.low * factor, 8),
                close=round(b.close * factor, 8),
                volume=b.volume, currency=b.currency,
                provider_id=b.provider_id, source_ref=b.source_ref,
                fetched_at=b.fetched_at,
                flags=tuple(dict.fromkeys(
                    [*b.flags, "split_adjusted"])),
            ))
        return out

    @staticmethod
    def _row(r: Any) -> CorporateAction:
        return CorporateAction(
            instrument_id=r["instrument_id"],
            action_type=ActionType(r["action_type"]),
            ex_date=r["ex_date"],
            ratio=r.get("ratio"), amount=r.get("amount"),
            currency=r.get("currency") or "",
            description=r.get("description") or "",
            provider_id=r.get("provider_id") or "",
            source_ref=r.get("source_ref") or "",
            created_at=r.get("created_at") or "",
            action_id=r.get("action_id") or "")
