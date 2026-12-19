"""Canonical instrument intelligence.

One persistent registry for all nine asset classes with robust
resolution: a ticker alone never identifies an instrument. Optional
linkage to ``omar_memory`` entities and ``omar_evidence`` provenance
claims happens at execution time (services may be absent — linkage
never blocks registration).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from omar_data.types import FilterSpec, FilterOp, SortSpec

from .errors import (
    AmbiguousInstrumentError,
    InstrumentConflictError,
    InstrumentNotFoundError,
    InstrumentValidationError,
)
from .models import content_hash, new_id, parse_iso, utcnow_iso
from .money import validate_currency
from .symbols import (
    normalize_exchange,
    normalize_symbol,
    search_key,
    symbol_variants,
    validate_identifier_value,
)
from .store import FinanceStore
from .types import (
    AssetClass,
    InstrumentStatus,
    MatchedBy,
    ResolutionResult,
    ResolutionStatus,
    SymbolChange,
)

#: finance asset class → omar_memory EntityType value
_MEMORY_ENTITY_TYPE: dict[AssetClass, str] = {
    AssetClass.EQUITY: "stock",
    AssetClass.ETF: "etf",
    AssetClass.CRYPTO: "cryptocurrency",
    AssetClass.FX: "currency",
    AssetClass.COMMODITY: "commodity",
    AssetClass.INDEX: "index",
    AssetClass.BOND: "bond",
    AssetClass.FUND: "fund",
    AssetClass.MACRO: "economic_indicator",
}

_MUTABLE_FIELDS = ("name", "market", "country", "quote_currency",
                   "base_currency", "sector", "industry")


@dataclass(frozen=True)
class CanonicalInstrument:
    """Immutable snapshot of one canonical instrument record."""

    instrument_id: str
    symbol: str
    asset_class: AssetClass
    exchange: str = ""
    market: str = ""
    country: str = ""
    name: str = ""
    quote_currency: str = ""
    base_currency: str = ""
    sector: str = ""
    industry: str = ""
    status: InstrumentStatus = InstrumentStatus.ACTIVE
    identifiers: Mapping[str, str] = field(default_factory=dict)
    provider_symbols: Mapping[str, str] = field(default_factory=dict)
    aliases: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)
    memory_entity_id: str = ""
    evidence_refs: tuple[str, ...] = ()
    status_reason: str = ""
    status_changed_at: str = ""
    created_at: str = ""
    updated_at: str = ""
    version: int = 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "symbol": self.symbol,
            "asset_class": self.asset_class.value,
            "exchange": self.exchange, "market": self.market,
            "country": self.country, "name": self.name,
            "quote_currency": self.quote_currency,
            "base_currency": self.base_currency,
            "sector": self.sector, "industry": self.industry,
            "status": self.status.value,
            "identifiers": dict(self.identifiers),
            "provider_symbols": dict(self.provider_symbols),
            "aliases": list(self.aliases),
            "metadata": dict(self.metadata),
            "memory_entity_id": self.memory_entity_id,
            "evidence_refs": list(self.evidence_refs),
            "status_reason": self.status_reason,
            "status_changed_at": self.status_changed_at,
            "created_at": self.created_at, "updated_at": self.updated_at,
            "version": self.version,
        }

    def to_acquire_instrument(self) -> Any:
        """Transport object for ``omar_acquire`` provider requests."""
        from omar_acquire.instruments import Instrument
        from .types import to_acquire
        return Instrument.create(
            self.symbol, to_acquire(self.asset_class),
            exchange=self.exchange, market=self.market, name=self.name,
            quote_currency=self.quote_currency,
            base_currency=self.base_currency,
            provider_symbols=dict(self.provider_symbols),
            aliases=tuple(self.aliases),
            metadata={"finance_status": self.status.value,
                      "country": self.country,
                      "sector": self.sector},
        )


def _row_to_instrument(row: Mapping[str, Any]) -> CanonicalInstrument:
    return CanonicalInstrument(
        instrument_id=row["instrument_id"],
        symbol=row["symbol"],
        asset_class=AssetClass.coerce(row["asset_class"]),
        exchange=row.get("exchange") or "",
        market=row.get("market") or "",
        country=row.get("country") or "",
        name=row.get("name") or "",
        quote_currency=row.get("quote_currency") or "",
        base_currency=row.get("base_currency") or "",
        sector=row.get("sector") or "",
        industry=row.get("industry") or "",
        status=InstrumentStatus(row.get("status") or "active"),
        identifiers=FinanceStore.loads(row.get("identifiers_json"), {}),
        provider_symbols=FinanceStore.loads(
            row.get("provider_symbols_json"), {}),
        aliases=tuple(FinanceStore.loads(row.get("aliases_json"), [])),
        metadata=FinanceStore.loads(row.get("metadata_json"), {}),
        memory_entity_id=row.get("memory_entity_id") or "",
        evidence_refs=tuple(FinanceStore.loads(
            row.get("evidence_refs_json"), [])),
        status_reason=row.get("status_reason") or "",
        status_changed_at=row.get("status_changed_at") or "",
        created_at=row.get("created_at") or "",
        updated_at=row.get("updated_at") or "",
        version=int(row.get("version") or 1),
    )


class InstrumentService:
    """Persistent canonical instrument registry + resolution."""

    def __init__(self, store: FinanceStore, *,
                 context: Any | None = None,
                 emit: Any | None = None) -> None:
        self._store = store
        self._context = context
        self._emit_fn = emit
        self._lock = threading.RLock()
        #: bounded record of optional-linkage failures (surfaced in
        #: health; linkage never blocks registration)
        self._link_errors: list[str] = []

    # -- emit -------------------------------------------------------------
    def _emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        if self._emit_fn is None:
            return
        try:
            self._emit_fn(topic, payload)
        except Exception:                     # noqa: BLE001 — never break
            pass

    # -- registration -----------------------------------------------------
    def register(self, symbol: str, asset_class: AssetClass | str, *,
                 exchange: str = "", market: str = "", country: str = "",
                 name: str = "", quote_currency: str = "",
                 base_currency: str = "", sector: str = "",
                 industry: str = "", status: InstrumentStatus | str =
                 InstrumentStatus.ACTIVE,
                 identifiers: Mapping[str, str] | None = None,
                 provider_symbols: Mapping[str, str] | None = None,
                 aliases: Sequence[str] = (),
                 metadata: Mapping[str, Any] | None = None,
                 actor: str = "api",
                 reason: str = "") -> tuple[CanonicalInstrument, bool]:
        """Register (idempotent) or update one canonical instrument.

        Returns ``(instrument, created)``. Conflicting re-registration
        of the same id updates mutable fields, bumps ``version`` and
        appends a revision — nothing is silently discarded.
        """
        ac = AssetClass.coerce(asset_class)
        sym = normalize_symbol(symbol)
        ex = normalize_exchange(exchange)
        if ac is AssetClass.MACRO and not sym:
            raise InstrumentValidationError("macro instruments need a code")
        iid = f"{ac.value}:{ex}:{sym}"
        now = utcnow_iso()

        idents = {str(k).strip().lower(): validate_identifier_value(k, v)
                  for k, v in dict(identifiers or {}).items()}
        prov = {str(k).strip(): normalize_symbol(v)
                for k, v in dict(provider_symbols or {}).items()}
        alias_norm = tuple(dict.fromkeys(
            normalize_symbol(a) for a in aliases))
        status_e = (status if isinstance(status, InstrumentStatus)
                    else InstrumentStatus(str(status)))

        with self._lock:
            existing = self._store.get_instrument(iid)
            if existing is None:
                row = {
                    "instrument_id": iid, "symbol": sym,
                    "norm_symbol": sym, "search_key": search_key(sym),
                    "asset_class": ac.value, "exchange": ex,
                    "market": str(market), "country": str(country).upper(),
                    "name": str(name), "quote_currency":
                        validate_currency(quote_currency)
                        if quote_currency else "",
                    "base_currency": validate_currency(base_currency)
                    if base_currency else "",
                    "sector": str(sector), "industry": str(industry),
                    "status": status_e.value,
                    "identifiers_json": self._store.dumps(idents),
                    "provider_symbols_json": self._store.dumps(prov),
                    "aliases_json": self._store.dumps(list(alias_norm)),
                    "metadata_json": self._store.dumps(dict(metadata or {})),
                    "memory_entity_id": "",
                    "evidence_refs_json": "[]",
                    "status_reason": reason, "status_changed_at": now,
                    "created_at": now, "updated_at": now, "version": 1,
                }
                saved = self._store.insert_instrument(row)
                self._index_provider_symbols(iid, prov, now)
                inst = _row_to_instrument(saved)
                self._link_memory(inst)
                self._record_provenance_claim(inst)
                self._mirror_to_acquire(inst)
                fresh = self._store.get_instrument(iid)
                inst = _row_to_instrument(fresh) if fresh else inst
                self._emit("finance.instrument.registered", {
                    "instrument_id": iid, "symbol": sym,
                    "asset_class": ac.value, "exchange": ex})
                return inst, True

            # existing — diff mutable content (metadata versioning)
            changes: dict[str, Any] = {}
            for f in _MUTABLE_FIELDS:
                new_v = {"name": name, "market": market, "country":
                         country.upper() if country else "",
                         "quote_currency": (validate_currency(quote_currency)
                                            if quote_currency else ""),
                         "base_currency": (validate_currency(base_currency)
                                           if base_currency else ""),
                         "sector": sector, "industry": industry}[f]
                if str(new_v) and str(new_v) != str(existing.get(f) or ""):
                    changes[f] = str(new_v)
            if idents:
                merged = dict(FinanceStore.loads(
                    existing.get("identifiers_json"), {}))
                merged.update(idents)
                if merged != FinanceStore.loads(
                        existing.get("identifiers_json"), {}):
                    changes["identifiers_json"] = self._store.dumps(merged)
            if prov:
                merged_p = dict(FinanceStore.loads(
                    existing.get("provider_symbols_json"), {}))
                merged_p.update(prov)
                changes["provider_symbols_json"] = self._store.dumps(merged_p)
            if alias_norm:
                old_a = FinanceStore.loads(
                    existing.get("aliases_json"), [])
                merged_a = list(dict.fromkeys([*old_a, *alias_norm]))
                if merged_a != old_a:
                    changes["aliases_json"] = self._store.dumps(merged_a)
            if metadata:
                merged_m = dict(FinanceStore.loads(
                    existing.get("metadata_json"), {}))
                merged_m.update(dict(metadata))
                changes["metadata_json"] = self._store.dumps(merged_m)
            if status_e.value != existing.get("status"):
                changes["status"] = status_e.value
                changes["status_reason"] = reason
                changes["status_changed_at"] = now

            if not changes:
                return _row_to_instrument(existing), False

            changes["updated_at"] = now
            try:
                saved = self._store.update_instrument(
                    iid, changes,
                    expected_version=int(existing.get("version") or 1))
            except Exception as exc:          # OCC race → honest conflict
                raise InstrumentConflictError(
                    f"instrument {iid} changed concurrently",
                    context={"instrument_id": iid,
                             "detail": str(exc)[:160]}) from exc
            self._index_provider_symbols(iid, prov, now)
            self._store.add_revision({
                "revision_id": new_id("rev"), "instrument_id": iid,
                "version": int(saved["version"]),
                "changed_json": self._store.dumps(
                    sorted(changes.keys())),
                "snapshot_json": self._store.dumps(
                    _row_to_instrument(saved).as_dict()),
                "actor": actor, "reason": reason, "created_at": now,
            })
            inst = _row_to_instrument(saved)
            self._link_memory(inst)
            self._mirror_to_acquire(inst)
            fresh = self._store.get_instrument(iid)
            if fresh is not None:
                inst = _row_to_instrument(fresh)
            self._emit("finance.instrument.updated", {
                "instrument_id": iid, "changed": sorted(changes.keys()),
                "version": inst.version})
            if "status" in changes:
                self._emit("finance.instrument.status_changed", {
                    "instrument_id": iid, "status": inst.status.value,
                    "reason": reason})
            return inst, False

    def _index_provider_symbols(self, iid: str,
                                prov: Mapping[str, str],
                                now: str) -> None:
        for pid, psym in prov.items():
            existing = self._store.find_by_provider_symbol(pid, psym)
            if existing is not None and existing["instrument_id"] != iid:
                raise InstrumentConflictError(
                    "provider symbol already mapped to another instrument",
                    context={"provider_id": pid,
                             "provider_symbol": psym,
                             "mapped_to": existing["instrument_id"],
                             "requested": iid})
            self._store.upsert_provider_symbol(pid, psym, iid)

    # -- optional linkage -------------------------------------------------
    def _link_memory(self, inst: CanonicalInstrument) -> None:
        """Attach a memory entity (best effort — service optional)."""
        if self._context is None or inst.memory_entity_id:
            return
        try:
            reg = self._context.try_resolve("memory.entity_registry")
            if reg is None:
                return
            existing = reg.find_by_identifier("instrument", inst.instrument_id)
            if existing:
                eid = existing[0].entity_id
            else:
                from omar_memory.models import ExternalIdentifier
                entity, _created = reg.create(
                    _MEMORY_ENTITY_TYPE[inst.asset_class],
                    inst.name or inst.symbol,
                    country=inst.country or None,
                    identifiers=[ExternalIdentifier(
                        id_type="instrument",
                        id_value=inst.instrument_id,
                        exchange=inst.exchange or None,
                        verified=True, source_ref="finance.core")],
                    metadata={"asset_class": inst.asset_class.value,
                              "symbol": inst.symbol,
                              "exchange": inst.exchange},
                )
                eid = entity.entity_id
            if eid and eid != inst.memory_entity_id:
                with self._lock:
                    cur = self._store.get_instrument(inst.instrument_id)
                    if cur is not None and not cur.get("memory_entity_id"):
                        self._store.patch_instrument(
                            inst.instrument_id,
                            {"memory_entity_id": eid})
        except Exception as exc:              # noqa: BLE001 — optional
            self._note_link_error("memory", exc)

    def _record_provenance_claim(self, inst: CanonicalInstrument) -> None:
        """Evidence: canonical identity is a system-derived provenance
        claim (best effort — evidence module optional)."""
        if self._context is None:
            return
        try:
            claims = self._context.try_resolve("claims.registry")
            if claims is None:
                return
            claim, _created = claims.create(
                text=(f"Instrument {inst.symbol} on "
                      f"{inst.exchange or 'n/a'} has canonical id "
                      f"{inst.instrument_id}"),
                category="provenance",
                subject=inst.instrument_id,
                predicate="canonical_identity",
                derivation_method="system_derived",
                extraction={"symbol": inst.symbol,
                            "exchange": inst.exchange,
                            "asset_class": inst.asset_class.value},
            )
            refs = list(inst.evidence_refs)
            if claim.claim_id not in refs:
                refs.append(claim.claim_id)
                with self._lock:
                    cur = self._store.get_instrument(inst.instrument_id)
                    if cur is not None:
                        self._store.patch_instrument(
                            inst.instrument_id,
                            {"evidence_refs_json":
                             self._store.dumps(refs)})
        except Exception as exc:              # noqa: BLE001 — optional
            self._note_link_error("evidence", exc)

    def _mirror_to_acquire(self, inst: CanonicalInstrument) -> None:
        """Keep the transport registry usable for provider requests."""
        if self._context is None:
            return
        try:
            reg = self._context.try_resolve("acquisition.instruments")
            if reg is None:
                return
            reg.register(inst.to_acquire_instrument())
        except Exception as exc:              # noqa: BLE001 — optional
            self._note_link_error("acquisition", exc)

    def _note_link_error(self, kind: str, exc: BaseException) -> None:
        with self._lock:
            self._link_errors.append(
                f"{kind}: {type(exc).__name__}: {exc}"[:300])
            del self._link_errors[:-20]

    # -- reads ------------------------------------------------------------
    def get(self, instrument_id: str) -> CanonicalInstrument | None:
        row = self._store.get_instrument(str(instrument_id))
        return _row_to_instrument(row) if row else None

    def require(self, instrument_id: str) -> CanonicalInstrument:
        inst = self.get(instrument_id)
        if inst is None:
            raise InstrumentNotFoundError(
                f"instrument not found: {instrument_id}",
                context={"instrument_id": str(instrument_id)[:64]})
        return inst

    def list(self, *, asset_class: AssetClass | str | None = None,
             status: InstrumentStatus | str | None = None,
             exchange: str = "", country: str = "",
             limit: int = 100, offset: int = 0
             ) -> list[CanonicalInstrument]:
        filters: list[FilterSpec] = []
        if asset_class is not None:
            filters.append(FilterSpec(
                "asset_class", value=AssetClass.coerce(asset_class).value))
        if status is not None:
            filters.append(FilterSpec(
                "status", value=(status.value if isinstance(
                    status, InstrumentStatus) else str(status))))
        if exchange:
            filters.append(FilterSpec(
                "exchange", value=normalize_exchange(exchange)))
        if country:
            filters.append(FilterSpec("country", value=country.upper()))
        rows = self._store.list_instruments(
            filters=filters,
            sorts=[SortSpec("instrument_id"), ],
            limit=limit, offset=offset)
        return [_row_to_instrument(r) for r in rows]

    def count(self, *, asset_class: AssetClass | str | None = None
              ) -> int:
        filters: list[FilterSpec] = []
        if asset_class is not None:
            filters.append(FilterSpec(
                "asset_class", value=AssetClass.coerce(asset_class).value))
        return self._store.count_instruments(filters=filters)

    def search(self, query: str, *, asset_class: AssetClass | str | None =
               None, status: InstrumentStatus | str | None = None,
               limit: int = 25) -> list[CanonicalInstrument]:
        """Bounded symbol/name/alias search (LIKE, never unbounded)."""
        q = str(query or "").strip()
        if not q:
            return []
        limit = max(1, min(int(limit), 50))
        like = f"%{q.upper()[:32]}%"
        filters: list[FilterSpec] = [
            FilterSpec("norm_symbol", op=FilterOp.LIKE, value=like),
        ]
        # name/alias search runs as a second bounded query merged in
        rows = list(self._store.list_instruments(
            filters=filters, limit=limit))
        if len(rows) < limit:
            extra = self._store.list_instruments(
                filters=[FilterSpec("name", op=FilterOp.LIKE,
                                    value=f"%{q[:32]}%")],
                limit=limit)
            seen = {r["instrument_id"] for r in rows}
            rows.extend(r for r in extra if r["instrument_id"] not in seen)
        if len(rows) < limit:
            alias_like = f'%"{q.upper()[:32]}"%'
            extra = self._store.list_instruments(
                filters=[FilterSpec("aliases_json", op=FilterOp.LIKE,
                                    value=alias_like)],
                limit=limit)
            seen = {r["instrument_id"] for r in rows}
            rows.extend(r for r in extra if r["instrument_id"] not in seen)
        out = [_row_to_instrument(r) for r in rows[:limit]]
        if asset_class is not None:
            ac = AssetClass.coerce(asset_class)
            out = [i for i in out if i.asset_class is ac]
        if status is not None:
            st = (status if isinstance(status, InstrumentStatus)
                  else InstrumentStatus(str(status)))
            out = [i for i in out if i.status is st]
        return out

    # -- resolution -------------------------------------------------------
    def resolve(self, symbol: str, *, exchange: str = "",
                asset_class: AssetClass | str | None = None,
                provider: str = "", provider_symbol: str = ""
                ) -> ResolutionResult:
        """Resolve a symbol/provider reference to ONE instrument.

        Order: explicit id → provider map → symbol+exchange → symbol
        (unique) → alias → name. Multiple hits return AMBIGUOUS with
        sorted candidates — never a silent pick.
        """
        with self._lock:
            raw = str(symbol or "").strip()
            # 1) explicit canonical id
            if raw.count(":") == 2 and self._store.get_instrument(raw):
                return ResolutionResult(
                    ResolutionStatus.EXACT, MatchedBy.INSTRUMENT_ID,
                    instrument_id=raw, reason="canonical id")

            # 2) provider symbol mapping
            if provider and provider_symbol:
                hit = self._store.find_by_provider_symbol(
                    provider, normalize_symbol(provider_symbol))
                if hit is not None:
                    row = self._store.get_instrument(hit["instrument_id"])
                    if row is None:
                        return ResolutionResult(
                            ResolutionStatus.CONFLICT,
                            matched_by=MatchedBy.PROVIDER_SYMBOL,
                            reason="provider map points to missing row",
                            candidates=(hit["instrument_id"],))
                    return ResolutionResult(
                        ResolutionStatus.EXACT,
                        MatchedBy.PROVIDER_SYMBOL,
                        instrument_id=row["instrument_id"],
                        reason=f"provider {provider}")

            try:
                sym = normalize_symbol(raw)
            except InstrumentValidationError:
                sym = ""      # e.g. company names — fall through to name

            variants = symbol_variants(sym) if sym else ()
            ex = normalize_exchange(exchange)
            ac = AssetClass.coerce(asset_class) if asset_class else None

            def _match(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
                out = rows
                if ac is not None:
                    out = [r for r in out if r["asset_class"] == ac.value]
                return out

            # 3) symbol + exchange (exact stored symbol first)
            if sym and ex:
                rows = self._store.list_instruments(filters=[
                    FilterSpec("exchange", value=ex),
                    FilterSpec("norm_symbol", op=FilterOp.IN,
                               value=list(variants)),
                ], limit=25)
                rows = _match(rows)
                if len(rows) == 1:
                    return ResolutionResult(
                        ResolutionStatus.EXACT, MatchedBy.SYMBOL_EXCHANGE,
                        instrument_id=rows[0]["instrument_id"],
                        reason=f"{sym}@{ex}")
                if len(rows) > 1:
                    return ResolutionResult(
                        ResolutionStatus.AMBIGUOUS,
                        MatchedBy.SYMBOL_EXCHANGE,
                        candidates=tuple(sorted(
                            r["instrument_id"] for r in rows)),
                        reason=f"multiple instruments for {sym}@{ex}")

            # 4) symbol across venues
            rows = _match(self._store.list_instruments(filters=[
                FilterSpec("norm_symbol", op=FilterOp.IN,
                           value=list(variants))], limit=25)) if sym else []
            if len(rows) == 1:
                return ResolutionResult(
                    ResolutionStatus.EXACT, MatchedBy.SYMBOL,
                    instrument_id=rows[0]["instrument_id"],
                    reason="unique symbol" if not ex else
                    f"unique symbol (requested @{ex or 'any'})")
            if len(rows) > 1:
                return ResolutionResult(
                    ResolutionStatus.AMBIGUOUS, MatchedBy.SYMBOL,
                    candidates=tuple(sorted(
                        r["instrument_id"] for r in rows)),
                    reason=f"symbol {sym} listed on multiple venues")

            # 5) aliases
            alias_hits: list[dict[str, Any]] = []
            for v in (variants if sym else ()) :
                alias_hits.extend(self._store.list_instruments(
                    filters=[FilterSpec(
                        "aliases_json", op=FilterOp.LIKE,
                        value=f'%"{v}"%')], limit=10))
            alias_hits = _match(alias_hits)
            uniq = {r["instrument_id"]: r for r in alias_hits}
            if len(uniq) == 1:
                return ResolutionResult(
                    ResolutionStatus.EXACT, MatchedBy.ALIAS,
                    instrument_id=next(iter(uniq)),
                    reason="matched alias")
            if len(uniq) > 1:
                return ResolutionResult(
                    ResolutionStatus.AMBIGUOUS, MatchedBy.ALIAS,
                    candidates=tuple(sorted(uniq)),
                    reason="alias matches multiple instruments")

            # 6) exact name (case-insensitive via LIKE on name)
            name_rows = self._store.list_instruments(filters=[
                FilterSpec("name", op=FilterOp.LIKE,
                           value=raw.upper()[:64])], limit=10)
            name_rows = _match(name_rows)
            # LIKE is case-insensitive only for ASCII in SQLite — accept
            # exact-insensitive matches post-filtered here:
            name_rows = [r for r in name_rows
                         if str(r.get("name", "")).upper()
                         == raw.upper()]
            if len(name_rows) == 1:
                return ResolutionResult(
                    ResolutionStatus.EXACT, MatchedBy.NAME,
                    instrument_id=name_rows[0]["instrument_id"],
                    reason="unique name match")
            if len(name_rows) > 1:
                return ResolutionResult(
                    ResolutionStatus.AMBIGUOUS, MatchedBy.NAME,
                    candidates=tuple(sorted(
                        r["instrument_id"] for r in name_rows)),
                    reason="name matches multiple instruments")

            return ResolutionResult(
                ResolutionStatus.NOT_FOUND,
                reason=f"no instrument for {sym or raw!r}"
                       + (f" @{ex}" if ex else ""))

    def resolve_or_raise(self, symbol: str, **kwargs: Any
                         ) -> CanonicalInstrument:
        res = self.resolve(symbol, **kwargs)
        if res.status is ResolutionStatus.EXACT:
            return self.require(res.instrument_id)
        if res.status is ResolutionStatus.AMBIGUOUS:
            raise AmbiguousInstrumentError(
                f"ambiguous instrument reference {symbol!r}",
                candidates=res.candidates,
                context={"symbol": str(symbol)[:32],
                         "reason": res.reason})
        raise InstrumentNotFoundError(
            f"instrument not found: {symbol}",
            context={"symbol": str(symbol)[:32], "reason": res.reason})

    # -- lifecycle edits --------------------------------------------------
    def add_alias(self, instrument_id: str, alias: str, *,
                  reason: str = "alias", actor: str = "api"
                  ) -> CanonicalInstrument:
        inst = self.require(instrument_id)
        norm = normalize_symbol(alias)
        if norm == inst.symbol or norm in inst.aliases:
            return inst
        aliases = list(inst.aliases) + [norm]
        return self._update(inst, {
            "aliases_json": self._store.dumps(
                list(dict.fromkeys(aliases)))},
            actor=actor, reason=reason)

    def change_symbol(self, instrument_id: str, new_symbol: str, *,
                      effective_from: str = "", reason: str = "",
                      source_ref: str = "", actor: str = "api"
                      ) -> CanonicalInstrument:
        """Record a ticker change (history preserved, never silent)."""
        inst = self.require(instrument_id)
        new_sym = normalize_symbol(new_symbol)
        if new_sym == inst.symbol:
            return inst
        if ":" in new_sym:
            raise InstrumentValidationError("symbol cannot contain ':'")
        now = utcnow_iso()
        with self._lock:
            # old ticker stays resolvable as an alias (history kept)
            old_aliases = list(inst.aliases)
            if inst.symbol not in old_aliases:
                old_aliases.append(inst.symbol)
            updated = self._update(inst, {
                "symbol": new_sym, "norm_symbol": new_sym,
                "search_key": search_key(new_sym),
                "aliases_json": self._store.dumps(
                    list(dict.fromkeys(old_aliases)))},
                actor=actor, reason=reason or "symbol_change")
            self._store.add_symbol_change({
                "change_id": new_id("sch"),
                "instrument_id": inst.instrument_id,
                "old_symbol": inst.symbol, "new_symbol": new_sym,
                "effective_from": effective_from or now,
                "reason": reason, "source_ref": source_ref,
                "created_at": now,
            })
        self._emit("finance.symbol.changed", {
            "instrument_id": inst.instrument_id,
            "old_symbol": inst.symbol, "new_symbol": new_sym,
            "reason": reason})
        return updated

    def set_status(self, instrument_id: str,
                   status: InstrumentStatus | str, *,
                   reason: str = "", at: str = "",
                   actor: str = "api") -> CanonicalInstrument:
        inst = self.require(instrument_id)
        st = (status if isinstance(status, InstrumentStatus)
              else InstrumentStatus(str(status)))
        now = utcnow_iso()
        updated = self._update(inst, {
            "status": st.value, "status_reason": str(reason)[:200],
            "status_changed_at": at or now},
            actor=actor, reason=reason or f"status:{st.value}")
        self._emit("finance.instrument.status_changed", {
            "instrument_id": inst.instrument_id,
            "status": st.value, "reason": reason})
        return updated

    def link_provider(self, instrument_id: str, provider_id: str,
                      provider_symbol: str) -> CanonicalInstrument:
        inst = self.require(instrument_id)
        pid = str(provider_id).strip()
        if not pid:
            raise InstrumentValidationError("provider_id required")
        psym = normalize_symbol(provider_symbol)
        existing = self._store.find_by_provider_symbol(pid, psym)
        if existing is not None and \
                existing["instrument_id"] != inst.instrument_id:
            raise InstrumentConflictError(
                "provider symbol already linked to another instrument",
                context={"provider_id": pid, "provider_symbol": psym,
                         "mapped_to": existing["instrument_id"]})
        self._store.upsert_provider_symbol(pid, psym,
                                           inst.instrument_id)
        prov = dict(inst.provider_symbols)
        prov[pid] = psym
        return self._update(inst, {
            "provider_symbols_json": self._store.dumps(prov)},
            actor="api", reason="provider_link")

    def revisions(self, instrument_id: str, *, limit: int = 50
                  ) -> list[dict[str, Any]]:
        return self._store.revisions(instrument_id, limit=limit)

    def symbol_history(self, instrument_id: str) -> list[SymbolChange]:
        rows = self._store.symbol_history(instrument_id)
        return [SymbolChange(
            instrument_id=r["instrument_id"],
            old_symbol=r["old_symbol"], new_symbol=r["new_symbol"],
            effective_from=r.get("effective_from") or "",
            reason=r.get("reason") or "",
            source_ref=r.get("source_ref") or "",
            created_at=r.get("created_at") or "") for r in rows]

    def duplicates(self) -> list[dict[str, Any]]:
        """Near-duplicate groups: same separator-folded key +
        exchange + asset class (e.g. BRK.B vs BRK-B)."""
        rows = self._store.list_instruments(limit=self._store.MAX_PAGE)
        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for r in rows:
            key = (str(r["search_key"]).replace("-", ""),
                   r.get("exchange") or "", r["asset_class"])
            groups.setdefault(key, []).append(r)
        out: list[dict[str, Any]] = []
        for key, members in sorted(groups.items()):
            ids = sorted(m["instrument_id"] for m in members)
            if len(ids) > 1 and key[0]:
                out.append({
                    "reason": "same folded symbol/exchange/asset_class",
                    "folded_symbol": key[0], "exchange": key[1],
                    "asset_class": key[2], "instrument_ids": ids,
                })
        return out

    # -- internals --------------------------------------------------------
    def _update(self, inst: CanonicalInstrument,
                changes: dict[str, Any], *, actor: str, reason: str
                ) -> CanonicalInstrument:
        changes = dict(changes)
        changes["updated_at"] = utcnow_iso()
        with self._lock:
            try:
                saved = self._store.update_instrument(
                    inst.instrument_id, changes,
                    expected_version=inst.version)
            except Exception as exc:          # noqa: BLE001
                raise InstrumentConflictError(
                    f"instrument {inst.instrument_id} changed concurrently",
                    context={"instrument_id": inst.instrument_id,
                             "detail": str(exc)[:160]}) from exc
            self._store.add_revision({
                "revision_id": new_id("rev"),
                "instrument_id": inst.instrument_id,
                "version": int(saved["version"]),
                "changed_json": self._store.dumps(sorted(changes.keys())),
                "snapshot_json": self._store.dumps(
                    _row_to_instrument(saved).as_dict()),
                "actor": actor, "reason": reason,
                "created_at": changes["updated_at"],
            })
        updated = _row_to_instrument(saved)
        self._emit("finance.instrument.updated", {
            "instrument_id": updated.instrument_id,
            "changed": sorted(k for k in changes
                              if k != "updated_at"),
            "version": updated.version})
        return updated


__all__ = [
    "CanonicalInstrument", "InstrumentService",
]
