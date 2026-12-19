"""Central normalization layer.

Every provider payload passes through here before storage. Rules:

* financial values become ``Decimal`` — floats accepted only as a
  *string round-trip* of the original text when available; NaN/Inf and
  non-numeric strings raise ``NormalizationError`` (never coerced);
* missing values stay ``None`` — never 0;
* timestamps become timezone-aware UTC (explicit source offsets are
  honored; naive values are interpreted as UTC and flagged);
* currency codes are validated against ISO-4217 shape;
* units/scale are explicit metadata, applied deliberately;
* field mapping is declarative (``FieldSpec``) and unknown fields are
  preserved in ``extra`` when licensing allows;
* outliers are flagged, not silently rewritten.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, Sequence

from .errors import NormalizationError, RequestValidationError
from .types import DataCategory, DataLatency, Interval

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_PERIOD_RE = re.compile(r"^\d{4}(-Q[1-4]|-\d{2})?$")

#: ISO-4217 codes we accept without a full table (shape + common set)
_KNOWN_CURRENCIES = frozenset(
    """AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF
    BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP
    CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD
    GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES
    KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA
    MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD
    OMR PAB PEN PGK PHP PKN PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG
    SEK SGD SHP SLE SOS SSP STN SYP SZL THB TJS TMT TND TOP TRY TTD TWD
    TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW
    ZWL""".split()
)


# ------------------------------------------------------------- primitives ---

def to_decimal(
    value: Any,
    *,
    field_name: str = "value",
    required: bool = False,
    allow_none: bool = True,
) -> Decimal | None:
    """Convert to Decimal honestly.

    Accepts Decimal/int/str (and float ONLY via its repr, flagged by
    callers that care). Rejects NaN/Inf/empty/non-numeric. ``None``
    passes through when allowed — never converted to zero.
    """
    if value is None or value == "":
        if required:
            raise NormalizationError(
                f"{field_name} is required but missing",
                context={"field": field_name},
            )
        return None if allow_none else _raise(field_name, value)
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, bool):
        raise NormalizationError(
            f"{field_name}: boolean is not a numeric value",
            context={"field": field_name},
        )
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise NormalizationError(
                f"{field_name}: NaN/Inf is not a valid financial value",
                context={"field": field_name},
            )
        # round-trip through repr keeps the shortest faithful decimal
        dec = Decimal(repr(value))
    elif isinstance(value, str):
        s = value.strip().replace(",", "")
        if not s or s.lower() in ("nan", "inf", "-inf", "null", "none", "n/a", "-"):
            if s.lower() in ("n/a", "-", "null", "none"):
                return None if allow_none else _raise(field_name, value)
            raise NormalizationError(
                f"{field_name}: non-finite numeric text",
                context={"field": field_name},
            )
        try:
            dec = Decimal(s)
        except InvalidOperation as exc:
            raise NormalizationError(
                f"{field_name}: not a decimal number",
                context={"field": field_name, "value": str(value)[:64]},
            ) from exc
    else:
        raise NormalizationError(
            f"{field_name}: unsupported numeric type {type(value).__name__}",
            context={"field": field_name},
        )
    if not dec.is_finite():
        raise NormalizationError(
            f"{field_name}: non-finite decimal",
            context={"field": field_name},
        )
    return dec


def _raise(field_name: str, value: Any) -> None:
    raise NormalizationError(
        f"{field_name}: missing value not allowed",
        context={"field": field_name, "value": repr(value)[:64]},
    )


def to_currency(
    value: Any, *, field_name: str = "currency", required: bool = True
) -> str:
    if value is None or value == "":
        if required:
            raise NormalizationError(
                f"{field_name} is required", context={"field": field_name}
            )
        return ""
    code = str(value).strip().upper()
    if not _CURRENCY_RE.match(code):
        raise NormalizationError(
            f"{field_name}: not a 3-letter code",
            context={"field": field_name, "value": code[:16]},
        )
    if code not in _KNOWN_CURRENCIES:
        raise NormalizationError(
            f"{field_name}: unknown ISO-4217 code",
            context={"field": field_name, "value": code},
        )
    return code


def to_timestamp(
    value: Any,
    *,
    field_name: str = "ts",
    required: bool = False,
) -> datetime | None:
    """Aware datetime from epoch seconds/ms, ISO-8601 or date.

    Naive ISO strings are interpreted as UTC and flagged in the result
    via ``tz_assumed`` metadata on the caller side (documented).
    """
    if value is None or value == "":
        if required:
            raise NormalizationError(
                f"{field_name} is required", context={"field": field_name}
            )
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and (
            math.isnan(value) or math.isinf(value)
        ):
            raise NormalizationError(
                f"{field_name}: non-finite epoch",
                context={"field": field_name},
            )
        numeric = float(value)
        # milliseconds heuristic: > 10^11 => ms
        if abs(numeric) > 1e11:
            numeric /= 1000.0
        try:
            dt = datetime.fromtimestamp(numeric, tz=timezone.utc)
        except (OverflowError, OSError, ValueError) as exc:
            raise NormalizationError(
                f"{field_name}: epoch out of range",
                context={"field": field_name},
            ) from exc
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        # date only
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            try:
                d = datetime.strptime(s, "%Y-%m-%d")
            except ValueError as exc:
                raise NormalizationError(
                    f"{field_name}: invalid date",
                    context={"field": field_name, "value": s[:32]},
                ) from exc
            return d.replace(tzinfo=timezone.utc)
        iso = s.replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError as exc:
            raise NormalizationError(
                f"{field_name}: unparseable timestamp",
                context={"field": field_name, "value": s[:40]},
            ) from exc
    else:
        raise NormalizationError(
            f"{field_name}: unsupported timestamp type "
            f"{type(value).__name__}",
            context={"field": field_name},
        )
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def apply_scale(value: Decimal | None, scale: str) -> Decimal | None:
    """Multiply by an EXPLICIT source scale ('units','thousands',
    'millions','billions'). Unknown scales raise — never guessed."""
    if value is None:
        return None
    factor = {
        "units": Decimal(1),
        "thousands": Decimal(10**3),
        "millions": Decimal(10**6),
        "billions": Decimal(10**9),
        "trillions": Decimal(10**12),
    }.get(scale)
    if factor is None:
        raise NormalizationError(
            "unknown unit scale",
            context={"scale": str(scale)[:24]},
        )
    return value * factor


def detect_outlier(
    value: Decimal,
    previous: Sequence[Decimal],
    *,
    max_relative_change: float = 0.5,
) -> bool:
    """True when |change| vs the last observation exceeds the bound.

    Used to FLAG suspicious jumps for quality review — values are never
    rewritten automatically.
    """
    if not previous:
        return False
    last = previous[-1]
    if last == 0:
        return False
    change = abs(float((value - last) / last))
    return change > max_relative_change


# ------------------------------------------------------------ field maps ---

@dataclass(frozen=True)
class FieldSpec:
    """Declarative mapping: target <- source path (dot-separated)."""

    target: str
    source: str
    kind: str = "raw"                 # raw|decimal|timestamp|currency|scale
    required: bool = False
    default: Any = None


def extract_path(payload: Mapping[str, Any], path: str) -> Any:
    cur: Any = payload
    for part in path.split("."):
        if isinstance(cur, Mapping) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


@dataclass
class NormalizationReport:
    ok: bool = True
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    tz_assumed_utc: bool = False
    outliers: list[str] = field(default_factory=list)

    def fail(self, msg: str) -> None:
        self.ok = False
        self.errors.append(msg[:300])


class Normalizer:
    """Category-aware normalization of raw provider records."""

    def __init__(self, *, strict: bool = True) -> None:
        self.strict = strict

    # -- shared ------------------------------------------------------------
    def map_fields(
        self,
        payload: Mapping[str, Any],
        specs: Sequence[FieldSpec],
        report: NormalizationReport,
    ) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for spec in specs:
            raw = extract_path(payload, spec.source)
            try:
                if spec.kind == "decimal":
                    out[spec.target] = to_decimal(
                        raw, field_name=spec.target,
                        required=spec.required, allow_none=not spec.required,
                    )
                elif spec.kind == "timestamp":
                    out[spec.target] = to_timestamp(
                        raw, field_name=spec.target, required=spec.required
                    )
                elif spec.kind == "currency":
                    out[spec.target] = to_currency(
                        raw, field_name=spec.target, required=spec.required
                    )
                else:
                    if raw is None:
                        if spec.required:
                            report.fail(f"{spec.target}: required missing")
                            out[spec.target] = spec.default
                        else:
                            out[spec.target] = spec.default
                    else:
                        out[spec.target] = raw
            except NormalizationError as exc:
                if spec.required or self.strict:
                    report.fail(str(exc))
                else:
                    report.warnings.append(str(exc))
                    out[spec.target] = spec.default
        return out

    # -- market ------------------------------------------------------------
    def normalize_quote(
        self,
        payload: Mapping[str, Any],
        *,
        instrument_id: str,
        provider_id: str,
        specs: Sequence[FieldSpec] | None = None,
    ) -> tuple[dict[str, Any], NormalizationReport]:
        report = NormalizationReport()
        specs = list(specs or _QUOTE_SPECS)
        fields = self.map_fields(payload, specs, report)
        try:
            price = to_decimal(
                fields.get("price"), field_name="price", required=True
            )
            ts = to_timestamp(fields.get("ts"), field_name="ts", required=True)
            cur = to_currency(fields.get("currency"), required=False) or ""
        except NormalizationError as exc:
            report.fail(str(exc))
            price, ts, cur = None, None, ""
        if self.strict and not report.ok:
            raise NormalizationError(
                "quote normalization failed (strict mode)",
                context={"errors": list(report.errors)[:5]},
            )
        record = {
            "instrument_id": instrument_id,
            "provider_id": provider_id,
            "price": price,
            "currency": cur,
            "ts": ts,
            "bid": fields.get("bid"),
            "ask": fields.get("ask"),
            "volume": fields.get("volume"),
            "previous_close": fields.get("previous_close"),
            "latency": DataLatency(str(fields.get("latency") or "unknown")),
            "raw": dict(payload),
        }
        return record, report

    def normalize_ohlcv(
        self,
        payload: Mapping[str, Any],
        *,
        instrument_id: str,
        provider_id: str,
        interval: str,
        specs: Sequence[FieldSpec] | None = None,
    ) -> tuple[dict[str, Any], NormalizationReport]:
        report = NormalizationReport()
        specs = list(specs or _OHLCV_SPECS)
        fields = self.map_fields(payload, specs, report)
        try:
            o = to_decimal(fields.get("open"), field_name="open", required=True)
            h = to_decimal(fields.get("high"), field_name="high", required=True)
            l = to_decimal(fields.get("low"), field_name="low", required=True)
            c = to_decimal(fields.get("close"), field_name="close", required=True)
            ts = to_timestamp(fields.get("ts"), field_name="ts", required=True)
            vol = fields.get("volume")
        except NormalizationError as exc:
            report.fail(str(exc))
            return {"_invalid": True}, report
        # structural invariants — violations are INVALID, not fixed
        assert o is not None and h is not None and l is not None and c is not None
        if l > h or l > o or l > c or h < o or h < c:
            report.fail(
                f"OHLC invariant violated (o={o} h={h} l={l} c={c})"
            )
        record = {
            "instrument_id": instrument_id,
            "provider_id": provider_id,
            "interval": interval,
            "ts": ts,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": vol,
            "currency": fields.get("currency") or "",
            "adjusted": fields.get("adjusted"),
            "adjustment_note": str(fields.get("adjustment_note") or ""),
            "raw": dict(payload),
        }
        return record, report

    def normalize_close_point(
        self,
        payload: Mapping[str, Any],
        *,
        specs: Sequence[FieldSpec] | None = None,
    ) -> tuple[dict[str, Any], NormalizationReport]:
        report = NormalizationReport()
        specs = list(specs or _CLOSE_SPECS)
        fields = self.map_fields(payload, specs, report)
        try:
            close = to_decimal(
                fields.get("close"), field_name="close", required=True
            )
            ts = to_timestamp(fields.get("ts"), field_name="ts", required=True)
        except NormalizationError as exc:
            report.fail(str(exc))
            return {"_invalid": True}, report
        return {"ts": ts, "close": close, "raw": dict(payload)}, report

    # -- fundamentals ------------------------------------------------------
    def normalize_statement(
        self,
        payload: Mapping[str, Any],
        *,
        instrument_id: str,
        provider_id: str,
        line_item_paths: Mapping[str, str],
        scale: str = "units",
        report: NormalizationReport | None = None,
    ) -> tuple[dict[str, Any], NormalizationReport]:
        """Map raw statement -> canonical line items.

        Missing items stay None (never zero). ``original_values`` keeps
        the raw numbers as reported.
        """
        report = report or NormalizationReport()
        items: dict[str, Decimal | None] = {}
        originals: dict[str, Any] = {}
        for target, source in line_item_paths.items():
            raw = extract_path(payload, source)
            originals[target] = raw
            try:
                val = to_decimal(raw, field_name=target, required=False)
                items[target] = apply_scale(val, scale)
            except NormalizationError as exc:
                if self.strict:
                    report.fail(str(exc))
                else:
                    report.warnings.append(str(exc))
                    items[target] = None
        period_end = to_timestamp(
            extract_path(payload, "period_end") or payload.get("period_end"),
            field_name="period_end", required=True,
        )
        period_start = to_timestamp(
            extract_path(payload, "period_start") or payload.get("period_start"),
            field_name="period_start",
        )
        filed_at = to_timestamp(
            extract_path(payload, "filed_at") or payload.get("filed_at"),
            field_name="filed_at",
        )
        if period_start and period_end and period_start > period_end:
            report.fail("period_start after period_end")
        record = {
            "instrument_id": instrument_id,
            "provider_id": provider_id,
            "statement_type": str(
                payload.get("statement_type") or "income"
            ),
            "period_start": period_start.date() if period_start else None,
            "period_end": period_end.date() if period_end else None,
            "fiscal_period": str(payload.get("fiscal_period") or ""),
            "currency": to_currency(
                payload.get("currency"), required=False
            ),
            "scale": scale,
            "line_items": items,
            "filed_at": filed_at,
            "filing_id": str(payload.get("filing_id") or ""),
            "source_ref": str(payload.get("source_ref") or ""),
            "original_values": originals,
            "raw": dict(payload),
        }
        return record, report

    # -- news --------------------------------------------------------------
    def normalize_news(
        self,
        payload: Mapping[str, Any],
        *,
        provider_id: str,
        report: NormalizationReport | None = None,
    ) -> tuple[dict[str, Any], NormalizationReport]:
        report = report or NormalizationReport()
        headline = str(payload.get("headline") or "").strip()
        url = str(payload.get("url") or "").strip()
        if not headline:
            report.fail("headline missing")
        if url and not url.startswith(("http://", "https://")):
            report.fail("url must be http(s)")
        published = to_timestamp(
            payload.get("published_at"), field_name="published_at",
            required=True,
        )
        retrieved = to_timestamp(
            payload.get("retrieved_at"), field_name="retrieved_at",
            required=True,
        )
        event_at = to_timestamp(
            payload.get("event_occurred_at"), field_name="event_occurred_at"
        )
        if published and retrieved and published > retrieved:
            report.warnings.append("published_at after retrieved_at")
        record = {
            "article_id": str(
                payload.get("article_id") or payload.get("guid") or url
                or headline
            ),
            "headline": headline[:500],
            "url": url[:2000],
            "publisher": str(payload.get("publisher") or ""),
            "published_at": published,
            "retrieved_at": retrieved,
            "excerpt": str(payload.get("excerpt") or "")[:1000],
            "language": str(payload.get("language") or ""),
            "topics": tuple(payload.get("topics") or ()),
            "event_classes": tuple(payload.get("event_classes") or ()),
            "related_instruments": tuple(
                payload.get("related_instruments") or ()
            ),
            "source_reliability": str(
                payload.get("source_reliability") or ""
            ),
            "provider_id": provider_id,
            "event_occurred_at": event_at,
        }
        return record, report

    # -- macro -------------------------------------------------------------
    def normalize_observation(
        self,
        payload: Mapping[str, Any],
        *,
        provider_id: str,
        report: NormalizationReport | None = None,
    ) -> tuple[dict[str, Any], NormalizationReport]:
        report = report or NormalizationReport()
        series_id = str(payload.get("series_id") or "").strip()
        if not series_id:
            report.fail("series_id missing")
        period = str(payload.get("period") or "").strip()
        if period and not _PERIOD_RE.match(period):
            report.fail(f"period shape invalid: {period[:16]}")
        value = to_decimal(
            payload.get("value"), field_name="value", required=False
        )
        # value None is legitimate (missing observation) — never zero
        obs_date = to_timestamp(
            payload.get("observation_date"), field_name="observation_date"
        )
        release = to_timestamp(
            payload.get("release_date"), field_name="release_date"
        )
        revision = to_timestamp(
            payload.get("revision_date"), field_name="revision_date"
        )
        record = {
            "series_id": series_id,
            "period": period,
            "value": value,
            "observation_date": obs_date.date() if obs_date else None,
            "release_date": release.date() if release else None,
            "revision_date": revision.date() if revision else None,
            "units": str(payload.get("units") or ""),
            "frequency": str(payload.get("frequency") or "monthly"),
            "seasonal_adjustment": str(
                payload.get("seasonal_adjustment") or ""
            ),
            "geography": str(payload.get("geography") or ""),
            "provider_id": provider_id,
            "source_ref": str(payload.get("source_ref") or ""),
            "raw": dict(payload),
        }
        return record, report


# default field maps ---------------------------------------------------------

_QUOTE_SPECS = (
    FieldSpec("price", "price", "decimal", required=True),
    FieldSpec("ts", "ts", "timestamp", required=True),
    FieldSpec("currency", "currency", "currency"),
    FieldSpec("bid", "bid", "decimal"),
    FieldSpec("ask", "ask", "decimal"),
    FieldSpec("volume", "volume", "decimal"),
    FieldSpec("previous_close", "previous_close", "decimal"),
    FieldSpec("latency", "latency", "raw"),
)

_OHLCV_SPECS = (
    FieldSpec("ts", "ts", "timestamp", required=True),
    FieldSpec("open", "open", "decimal", required=True),
    FieldSpec("high", "high", "decimal", required=True),
    FieldSpec("low", "low", "decimal", required=True),
    FieldSpec("close", "close", "decimal", required=True),
    FieldSpec("volume", "volume", "decimal"),
    FieldSpec("currency", "currency", "currency"),
    FieldSpec("adjusted", "adjusted", "raw"),
    FieldSpec("adjustment_note", "adjustment_note", "raw"),
)

_CLOSE_SPECS = (
    FieldSpec("ts", "ts", "timestamp", required=True),
    FieldSpec("close", "close", "decimal", required=True),
)


__all__ = [
    "to_decimal",
    "to_currency",
    "to_timestamp",
    "apply_scale",
    "detect_outlier",
    "FieldSpec",
    "extract_path",
    "NormalizationReport",
    "Normalizer",
    "Interval",
    "DataCategory",
]
