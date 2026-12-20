"""Corporate actions — splits, dividends, and documented
back-adjustment of historical price series."""

from __future__ import annotations

import threading
import hashlib
import json
import math
from datetime import datetime, timezone
from typing import Any, Sequence

from omar_data.types import FilterSpec

from omar_finance.errors import MarketDataError

from .store import MarketStore
from .types import ActionType, Bar, CorporateAction, CorporateActionRevision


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

    @staticmethod
    def _revision_time(value: str, name: str) -> str:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (ValueError, AttributeError, TypeError) as exc:
            raise MarketDataError(f"{name} must be a timezone-aware ISO timestamp") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise MarketDataError(f"{name} must be a timezone-aware ISO timestamp")
        return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")

    def _revision_id(self, instrument_id: str, provider_id: str, event_id: str,
                     revision_number: int) -> str:
        data = json.dumps([self._store.namespace, instrument_id, provider_id, event_id, revision_number],
                          ensure_ascii=True, separators=(",", ":"))
        return "car-" + hashlib.sha256(data.encode()).hexdigest()

    @staticmethod
    def _revision(row: Any) -> CorporateActionRevision:
        return CorporateActionRevision(
            revision_id=row["revision_id"], event_id=row["event_id"],
            instrument_id=row["instrument_id"], provider_id=row["provider_id"],
            source_ref=row["source_ref"], revision_number=int(row["revision_number"]),
            action_type=ActionType(row["action_type"]), effective_at=row["effective_at"],
            published_at=row["published_at"], available_at=row["available_at"],
            recorded_at=row["recorded_at"], ratio=row.get("ratio"),
            amount=row.get("amount"), currency=row.get("currency") or "")

    def record_revision(self, *, instrument_id: str, provider_id: str,
                        source_ref: str, event_id: str, revision_number: int,
                        action_type: ActionType | str, effective_at: str,
                        published_at: str, available_at: str,
                        ratio: float | None = None, amount: float | None = None,
                        currency: str = "") -> CorporateActionRevision:
        """Append a source-specific revision; never infer historical clocks.

        This records observations separately from legacy action records. It
        does not establish that the provider's timestamps are truthful, nor
        make legacy backtests point-in-time safe.
        """
        for name, value in (("instrument_id", instrument_id), ("provider_id", provider_id),
                            ("source_ref", source_ref), ("event_id", event_id)):
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise MarketDataError(f"{name} must be a nonempty string of at most 256 characters")
        if isinstance(revision_number, bool) or not isinstance(revision_number, int) or not 1 <= revision_number <= 10000:
            raise MarketDataError("revision_number must be an integer in [1, 10000]")
        try:
            at = action_type if isinstance(action_type, ActionType) else ActionType(action_type)
        except (ValueError, TypeError) as exc:
            raise MarketDataError("unknown corporate-action type") from exc
        if at not in (ActionType.SPLIT, ActionType.REVERSE_SPLIT, ActionType.DIVIDEND):
            raise MarketDataError("unsupported corporate-action revision type")
        if at in (ActionType.SPLIT, ActionType.REVERSE_SPLIT):
            if ratio is None or not math.isfinite(ratio) or ratio <= 0 or amount is not None:
                raise MarketDataError("split revision requires finite positive ratio and no amount")
        elif amount is None or not math.isfinite(amount) or amount < 0 or ratio is not None:
            raise MarketDataError("dividend revision requires finite non-negative amount and no ratio")
        if not isinstance(currency, str):
            raise MarketDataError("currency must be a string")
        if at == ActionType.DIVIDEND and (not isinstance(currency, str) or len(currency) != 3 or not currency.isascii() or not currency.isalpha()):
            raise MarketDataError("dividend currency must be an explicit three-letter code")
        effective = self._revision_time(effective_at, "effective_at")
        published = self._revision_time(published_at, "published_at")
        available = self._revision_time(available_at, "available_at")
        if available < published:
            raise MarketDataError("available_at must not precede published_at")
        rid = self._revision_id(instrument_id, provider_id, event_id, revision_number)
        content = {"revision_id": rid, "event_id": event_id, "instrument_id": instrument_id,
                   "provider_id": provider_id, "source_ref": source_ref,
                   "revision_number": revision_number, "action_type": at.value,
                   "effective_at": effective, "published_at": published,
                   "available_at": available, "ratio": ratio, "amount": amount,
                   "currency": currency.upper() if currency else ""}
        with self._lock:
            existing = self._store.get_action_revision(rid)
            if existing:
                if any(existing.get(k) != v for k, v in content.items()):
                    raise MarketDataError("conflicting content for existing corporate-action revision")
                return self._revision(existing)
            if revision_number > 1:
                prior_id = self._revision_id(instrument_id, provider_id, event_id, revision_number - 1)
                if self._store.get_action_revision(prior_id) is None:
                    raise MarketDataError("previous corporate-action revision is missing")
            content["recorded_at"] = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            return self._revision(self._store.insert_action_revision(content))

    def revisions_as_of(self, instrument_id: str, *, at: str) -> list[CorporateActionRevision]:
        """Most recent known revision per provider/event at an aware instant.

        Requires both source availability and local ingestion no later than
        the boundary. Providers remain separate; disagreements are not merged.
        This is system knowledge, not a claim about all historical sources.
        """
        boundary = self._revision_time(at, "at")
        found: dict[tuple[str, str], CorporateActionRevision] = {}
        offset = 0
        while True:
            rows = self._store.list_action_revisions(instrument_id, offset=offset)
            for row in rows:
                revision = self._revision(row)
                if revision.available_at <= boundary and revision.recorded_at <= boundary:
                    key = (revision.provider_id, revision.event_id)
                    if key not in found or revision.revision_number > found[key].revision_number:
                        found[key] = revision
            if len(rows) < 500:
                break
            offset += len(rows)
            if offset >= 10000:
                raise MarketDataError("corporate-action history exceeds 10000 record bound")
        return [found[key] for key in sorted(found)]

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
