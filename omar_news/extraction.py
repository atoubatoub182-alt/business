"""Entity extraction — rule-based, offline, finance-linked.

Sources of truth:
- finance.instruments registry (canonical names/symbols) when the
  finance module is available — extracted companies get their
  canonical instrument_id;
- deterministic patterns: $TICKER, ALL-CAP tickers, person titles,
  index names, currency codes.

No LLM calls here (offline-deterministic); AI-assisted extraction
is a later integration concern and must not be required.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Iterable, Sequence

from .types import Entity, EntityKind, NewsItem

_PERSON_TITLES = ("ceo", "cfo", "cto", "coo", "chairman", "president",
                  "director", "founder", "partner")

_INDEX_NAMES = {
    "s&p 500": "S&P 500", "s&p500": "S&P 500",
    "nasdaq": "NASDAQ", "dow jones": "Dow Jones",
    "ftse 100": "FTSE 100", "dax": "DAX",
    "nikkei": "Nikkei 225", "hang seng": "Hang Seng",
}

_SECTOR_NAMES = {
    "technology": "Technology", "semiconductor": "Semiconductors",
    "semiconductors": "Semiconductors", "banking": "Banking",
    "energy": "Energy", "healthcare": "Healthcare",
    "pharma": "Pharmaceuticals", "retail": "Retail",
    "automotive": "Automotive", "defense": "Defense",
}

_CURRENCIES = {"usd", "eur", "gbp", "jpy", "cny", "chf", "cad",
               "aud", "btc", "eth"}

_GENERIC_SUFFIXES = frozenset((
    "corp", "corporation", "inc", "incorporated", "ltd", "limited",
    "company", "group", "holdings", "plc", "sa", "ag", "nv", "kgaa",
    "technologies", "technology", "systems", "international", "the",
    "co", "co.", "llc", "lp", "trust", "reit"))

_Ticker_RE = re.compile(r"\$([A-Z]{1,6})\b")
_AnyTicker_RE = re.compile(r"\b([A-Z]{2,6})\b")
_Person_RE = re.compile(
    r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})\s*,?\s+(?:the\s+)?"
    r"(CEO|CFO|CTO|COO|Chairman|President|Founder)\b")
_PersonTitleFirst_RE = re.compile(
    r"\b(CEO|CFO|CTO|COO|Chairman|President|Founder)\s+"
    r"([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})\b")


class EntityExtractor:
    def __init__(self, *,
                 instruments: Any | None = None,
                 max_entities: int = 25) -> None:
        """``instruments`` is an optional finance.instruments
        service (needs .resolve()/.list_instruments-like lookup)."""
        self._instruments = instruments
        self._max = max_entities
        self._catalog: list[tuple[str, str, str]] | None = None
        # (norm_name, instrument_id, symbol)

    # -- finance catalog (lazy, bounded) ---------------------------------
    def _load_catalog(self) -> list[tuple[str, str, str]]:
        if self._catalog is not None:
            return self._catalog
        catalog: list[tuple[str, str, str]] = []
        svc = self._instruments
        if svc is not None:
            try:
                rows = svc.list() if hasattr(svc, "list") else []
                for r in rows[:5000]:
                    d = (r.as_dict() if hasattr(r, "as_dict")
                         else (dict(r) if isinstance(r, dict) else {}))
                    if d.get("status") not in (None, "", "active"):
                        continue
                    name = str(d.get("name") or "").strip()
                    sym = str(d.get("symbol") or "").strip()
                    iid = str(d.get("instrument_id") or "")
                    if name:
                        low = name.lower()
                        catalog.append((low, iid, sym))
                        first = low.split()[0] if low.split() else ""
                        if first and first not in _GENERIC_SUFFIXES \
                                and len(first) >= 4 and \
                                first != low:
                            catalog.append((first, iid, sym))
                    if sym:
                        catalog.append((sym.lower(), iid, sym))
            except Exception:                 # noqa: BLE001 — offline
                catalog = []
        self._catalog = catalog
        return catalog

    # -- extraction ------------------------------------------------------
    def extract(self, item: NewsItem) -> list[Entity]:
        text = f"{item.headline} {item.excerpt}"
        found: dict[str, Entity] = {}

        def add(entity: Entity) -> None:
            if entity.key() not in found and len(found) < self._max:
                found[entity.key()] = entity

        # 1) finance registry match (longest names first)
        lowered = text.lower()
        for norm_name, iid, sym in sorted(self._load_catalog(),
                                          key=lambda t: -len(t[0])):
            if len(norm_name) < 3:
                continue
            if norm_name in lowered:
                add(Entity(EntityKind.COMPANY,
                           norm_name.title() if sym else norm_name,
                           instrument_id=iid))
                if sym and len(found) >= self._max:
                    break

        # 2) $TICKER mentions → try registry symbol resolution
        for m in _Ticker_RE.finditer(text):
            sym = m.group(1)
            iid = ""
            for norm_name, c_iid, c_sym in self._load_catalog():
                if c_sym and c_sym.lower() == sym.lower():
                    iid = c_iid
                    break
            add(Entity(EntityKind.TICKER, sym, instrument_id=iid))

        # 3) persons (name-first and title-first forms)
        for m in _Person_RE.finditer(text):
            add(Entity(EntityKind.PERSON,
                       f"{m.group(1)} ({m.group(2)})",
                       confidence=0.8))
        for m in _PersonTitleFirst_RE.finditer(text):
            add(Entity(EntityKind.PERSON,
                       f"{m.group(2)} ({m.group(1)})",
                       confidence=0.8))

        # 4) indexes
        for low, proper in _INDEX_NAMES.items():
            if low in lowered:
                add(Entity(EntityKind.INDEX, proper, confidence=0.9))

        # 5) sectors
        for low, proper in _SECTOR_NAMES.items():
            if re.search(rf"\b{re.escape(low)}\b", lowered):
                add(Entity(EntityKind.SECTOR, proper, confidence=0.7))

        # 6) currencies (word-boundary, lowercase tokens)
        words = set(re.findall(r"[a-z]{3}", lowered))
        for cur in _CURRENCIES & words:
            add(Entity(EntityKind.CURRENCY, cur.upper(),
                       confidence=0.6))

        return list(found.values())

    def entities_for_items(self, items: Iterable[NewsItem]
                           ) -> dict[str, list[Entity]]:
        return {it.item_id: self.extract(it) for it in items}
