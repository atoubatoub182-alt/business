"""Universal financial instrument identity.

A ticker symbol alone is NEVER assumed to be globally unique: identity
is ``(symbol, exchange, asset_class)`` with a canonical instrument id,
provider mappings, aliases, validation, resolution and collision
detection.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Any, Mapping

from .errors import (
    InstrumentAmbiguityError,
    InstrumentNotFoundError,
    RequestValidationError,
)
from .types import AssetClass

_SYMBOL_RE = re.compile(r"^[A-Za-z0-9._:^=/-]{1,32}$")
_EXCHANGE_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def validate_symbol(symbol: str) -> str:
    """Normalize + validate a provider/user symbol (no SQL/URL use)."""
    if not isinstance(symbol, str) or not symbol.strip():
        raise RequestValidationError(
            "symbol must be a non-empty string",
            context={"symbol": repr(symbol)},
        )
    s = symbol.strip()
    if not _SYMBOL_RE.match(s):
        raise RequestValidationError(
            "symbol contains unsupported characters",
            context={"symbol": s[:32]},
        )
    return s


def validate_exchange(exchange: str) -> str:
    if not isinstance(exchange, str) or not _EXCHANGE_RE.match(exchange.strip()):
        raise RequestValidationError(
            "exchange must be a short alphanumeric token",
            context={"exchange": repr(exchange)},
        )
    return exchange.strip().upper()


def canonical_instrument_id(
    asset_class: AssetClass,
    symbol: str,
    exchange: str = "",
) -> str:
    """Deterministic canonical id: ``<asset_class>:<exchange>:<SYMBOL>``.

    Exchange may be empty for globally-unique classes (e.g. crypto
    slugs) but resolution still requires disambiguation on collisions.
    """
    sym = validate_symbol(symbol).upper()
    ex = validate_exchange(exchange) if exchange else ""
    return f"{asset_class.value}:{ex}:{sym}"


@dataclass(frozen=True)
class Instrument:
    """Normalized instrument identity."""

    instrument_id: str
    symbol: str
    asset_class: AssetClass
    exchange: str = ""
    market: str = ""
    name: str = ""
    quote_currency: str = ""
    base_currency: str = ""
    #: provider_id -> provider-native symbol/id
    provider_symbols: Mapping[str, str] = field(default_factory=dict)
    aliases: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        symbol: str,
        asset_class: AssetClass | str,
        *,
        exchange: str = "",
        market: str = "",
        name: str = "",
        quote_currency: str = "",
        base_currency: str = "",
        provider_symbols: Mapping[str, str] | None = None,
        aliases: tuple[str, ...] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> "Instrument":
        ac = (
            asset_class
            if isinstance(asset_class, AssetClass)
            else AssetClass(str(asset_class).lower())
        )
        sym = validate_symbol(symbol)
        ex = validate_exchange(exchange) if exchange else ""
        return cls(
            instrument_id=canonical_instrument_id(ac, sym, ex),
            symbol=sym,
            asset_class=ac,
            exchange=ex,
            market=market,
            name=name,
            quote_currency=quote_currency.upper() if quote_currency else "",
            base_currency=base_currency.upper() if base_currency else "",
            provider_symbols=dict(provider_symbols or {}),
            aliases=tuple(aliases),
            metadata=dict(metadata or {}),
        )

    def provider_symbol(self, provider_id: str) -> str:
        return self.provider_symbols.get(provider_id, self.symbol)

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "symbol": self.symbol,
            "asset_class": self.asset_class.value,
            "exchange": self.exchange,
            "market": self.market,
            "name": self.name,
            "quote_currency": self.quote_currency,
            "base_currency": self.base_currency,
            "provider_symbols": dict(self.provider_symbols),
            "aliases": list(self.aliases),
        }


class InstrumentRegistry:
    """Thread-safe registry with collision detection and resolution.

    Insertion order is preserved so resolution is deterministic.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._by_id: dict[str, Instrument] = {}
        #: normalized lookup key -> instrument ids (may be >1 => collision)
        self._index: dict[tuple[str, str, str], list[str]] = {}
        self._alias_index: dict[str, list[str]] = {}

    # -- registration ------------------------------------------------------
    def register(self, instrument: Instrument) -> Instrument:
        with self._lock:
            existing = self._by_id.get(instrument.instrument_id)
            if existing is not None and existing != instrument:
                # identical re-registration is idempotent; different
                # content under the same id is a caller bug
                if existing.as_dict() != instrument.as_dict():
                    raise RequestValidationError(
                        "instrument_id already registered with different data",
                        context={"instrument_id": instrument.instrument_id},
                    )
                return existing
            self._by_id[instrument.instrument_id] = instrument
            key = (
                instrument.symbol.upper(),
                instrument.exchange,
                instrument.asset_class.value,
            )
            self._index.setdefault(key, [])
            if instrument.instrument_id not in self._index[key]:
                self._index[key].append(instrument.instrument_id)
            # symbol-only index for collision reporting
            for alias in (instrument.symbol, *instrument.aliases):
                self._alias_index.setdefault(alias.upper(), [])
                if instrument.instrument_id not in self._alias_index[alias.upper()]:
                    self._alias_index[alias.upper()].append(instrument.instrument_id)
            return instrument

    def register_many(self, instruments: list[Instrument]) -> list[Instrument]:
        return [self.register(i) for i in instruments]

    # -- lookup ------------------------------------------------------------
    def get(self, instrument_id: str) -> Instrument | None:
        with self._lock:
            return self._by_id.get(instrument_id)

    def __len__(self) -> int:
        with self._lock:
            return len(self._by_id)

    def all(self) -> list[Instrument]:
        with self._lock:
            return list(self._by_id.values())

    def resolve(
        self,
        symbol: str,
        *,
        exchange: str = "",
        asset_class: AssetClass | str | None = None,
        require_unique: bool = True,
    ) -> Instrument:
        """Resolve a symbol to exactly one instrument.

        Without an exchange (and/or asset class), if the symbol maps to
        several instruments an ``InstrumentAmbiguityError`` lists the
        candidates — symbols are never assumed globally unique.
        """
        sym = validate_symbol(symbol).upper()
        ex = validate_exchange(exchange) if exchange else ""
        with self._lock:
            if ex or asset_class is not None:
                candidates: list[str] = []
                if asset_class is not None:
                    ac = (
                        asset_class
                        if isinstance(asset_class, AssetClass)
                        else AssetClass(str(asset_class).lower())
                    )
                    key = (sym, ex, ac.value)
                    candidates = list(self._index.get(key, []))
                    if not candidates and not ex:
                        # exchange unspecified: scan by symbol + class
                        # across exchanges (still never silently pick
                        # when several remain)
                        for (s, _e, c), ids in self._index.items():
                            if s == sym and c == ac.value:
                                candidates.extend(ids)
                    if not candidates and ex:
                        # relax asset class but keep exchange
                        for (s, e, _), ids in self._index.items():
                            if s == sym and e == ex:
                                candidates.extend(ids)
                else:
                    for (s, e, _), ids in self._index.items():
                        if s == sym and e == ex:
                            candidates.extend(ids)
                candidates = list(dict.fromkeys(candidates))
            else:
                candidates = list(self._alias_index.get(sym, []))

            if not candidates:
                raise InstrumentNotFoundError(
                    "no instrument matches symbol",
                    context={
                        "symbol": sym,
                        "exchange": ex,
                        "asset_class": (
                            asset_class.value
                            if isinstance(asset_class, AssetClass)
                            else asset_class
                        ),
                    },
                )
            if len(candidates) > 1 and require_unique:
                raise InstrumentAmbiguityError(
                    "symbol maps to multiple instruments; specify exchange "
                    "or asset_class",
                    context={"symbol": sym, "candidates": sorted(candidates)},
                )
            return self._by_id[candidates[0]]

    # -- collisions --------------------------------------------------------
    def collisions(self) -> dict[str, list[str]]:
        """Symbols shared by more than one instrument (expected across
        exchanges — reported, not silently merged)."""
        with self._lock:
            return {
                sym: sorted(ids)
                for sym, ids in self._alias_index.items()
                if len(ids) > 1
            }

    def duplicates_for(self, instrument: Instrument) -> list[str]:
        with self._lock:
            ids = self._alias_index.get(instrument.symbol.upper(), [])
            return [i for i in ids if i != instrument.instrument_id]

    # -- persistence helpers ----------------------------------------------
    def export(self) -> list[dict[str, Any]]:
        return [i.as_dict() for i in self.all()]

    def import_dicts(self, rows: list[dict[str, Any]]) -> int:
        n = 0
        for row in rows:
            self.register(
                Instrument.create(
                    row["symbol"],
                    row["asset_class"],
                    exchange=row.get("exchange", ""),
                    market=row.get("market", ""),
                    name=row.get("name", ""),
                    quote_currency=row.get("quote_currency", ""),
                    base_currency=row.get("base_currency", ""),
                    provider_symbols=row.get("provider_symbols") or {},
                    aliases=tuple(row.get("aliases") or ()),
                    metadata=row.get("metadata") or {},
                )
            )
            n += 1
        return n


__all__ = [
    "Instrument",
    "InstrumentRegistry",
    "canonical_instrument_id",
    "validate_symbol",
    "validate_exchange",
]
