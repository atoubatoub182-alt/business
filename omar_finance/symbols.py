"""Symbol & exchange normalization.

Never assume a ticker uniquely identifies an instrument — these
helpers only produce *comparison keys*; uniqueness decisions belong
to :class:`omar_finance.instruments.InstrumentService.resolve`.
"""

from __future__ import annotations

import re

from .errors import InstrumentValidationError

# Conservative charset: letters, digits, and the separator family
# actually seen across venues (dot/slash/underscore/hyphen/colon).
_SYMBOL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/:]{0,31}$")
_EXCHANGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,15}$")

# Common exchange aliases → canonical venue token (upper-case).
EXCHANGE_ALIASES: dict[str, str] = {
    "NASDAQ": "XNAS", "NYSE": "XNYS", "AMEX": "XASE", "NYSEAMERICAN": "XASE",
    "LSE": "XLON", "TSE": "XTKS", "TSX": "XTSE", "HKEX": "XHKG",
    "EURONEXT": "XAMS", "FWB": "XFRA", "XETRA": "XETR",
    "BINANCE": "BINANCE", "COINBASE": "COINBASE", "BITSTAMP": "BITSTAMP",
    "FOREX": "FOREX", "OTC": "OTC", "CRYPTO": "CRYPTO",
}


def normalize_symbol(symbol: str) -> str:
    """Conservative normalization: trim + upper-case only.

    Case folding and whitespace are safe; separator rewriting (``BRK.B``
    vs ``BRK-B``) is NOT applied to the stored symbol because provider
    conventions differ — use :func:`symbol_variants` for matching.
    """
    if not isinstance(symbol, str) or not symbol.strip():
        raise InstrumentValidationError(
            "symbol must be a non-empty string",
            context={"symbol": repr(symbol)[:40]})
    s = symbol.strip().upper()
    if not _SYMBOL_RE.match(s):
        raise InstrumentValidationError(
            "symbol contains unsupported characters",
            context={"symbol": s[:32]})
    if len(s) > 32:
        raise InstrumentValidationError(
            "symbol too long", context={"length": len(s)})
    return s


def normalize_exchange(exchange: str) -> str:
    """Trim + upper + alias map (``NASDAQ``→``XNAS``). Empty stays empty."""
    if exchange is None:
        return ""
    if not isinstance(exchange, str):
        raise InstrumentValidationError(
            "exchange must be a string", context={"type": type(exchange).__name__})
    e = exchange.strip().upper()
    if not e:
        return ""
    if not _EXCHANGE_RE.match(e):
        raise InstrumentValidationError(
            "exchange contains unsupported characters",
            context={"exchange": e[:16]})
    return EXCHANGE_ALIASES.get(e, e)


def search_key(symbol: str) -> str:
    """Aggressive comparison key for duplicate/near-match detection:
    upper-case with separator family folded to ``-``."""
    s = normalize_symbol(symbol)
    return re.sub(r"[._/:]", "-", s)


def symbol_variants(symbol: str) -> tuple[str, ...]:
    """Plausible stored forms of one ticker (for cross-provider match):
    original upper form, separator-folded form, dot↔dash variants."""
    base = normalize_symbol(symbol)
    out: dict[str, None] = {base: None}
    folded = search_key(symbol)
    out[folded] = None
    if "-" in folded:
        out[folded.replace("-", ".")] = None
        out[folded.replace("-", "")] = None
    if "." in base:
        out[base.replace(".", "-")] = None
        out[base.replace(".", "")] = None
    return tuple(out)


def normalize_identifier_kind(kind: str) -> str:
    k = str(kind).strip().lower()
    if k not in {"isin", "cusip", "sedol", "figi", "ticker", "instrument",
                 "provider_symbol", "wikidata", "lei"}:
        raise InstrumentValidationError(
            f"unsupported identifier kind {kind!r}",
            context={"kind": k[:32]})
    return k


def validate_identifier_value(kind: str, value: str) -> str:
    kind = normalize_identifier_kind(kind)
    v = str(value).strip().upper() if kind in {"isin", "cusip", "sedol",
                                               "figi", "lei"} \
        else str(value).strip()
    if not v or len(v) > 64:
        raise InstrumentValidationError(
            "identifier value must be 1..64 chars",
            context={"kind": kind})
    if kind == "isin" and not re.match(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$", v):
        raise InstrumentValidationError(
            "ISIN must be 2 letters + 9 alnum + check char",
            context={"value": v[:20]})
    return v
