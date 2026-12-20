"""Correlation & exposure intelligence.

Historical correlation is treated as an ASSOCIATION that may change
— every result carries an explicit instability check (recent vs
prior window) and a non-stability disclaimer. Concentration uses
HHI. Sector/currency exposure uses whatever instrument metadata is
actually available; missing metadata is reported as unknown, never
guessed.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping, Sequence

from omar_backtest.risk import correlation as _corr
from omar_quant.errors import QuantError


class ExposureError(QuantError):
    pass


def returns_series(closes: Sequence[float]) -> list[float]:
    out = []
    for i in range(1, len(closes)):
        if closes[i - 1] <= 0 or closes[i] <= 0:
            raise ExposureError("prices must be positive; missing returns cannot be fabricated")
        out.append(closes[i] / closes[i - 1] - 1.0)
    return out


def correlation_matrix(series: Mapping[str, Sequence[float]]) -> dict[str, Any]:
    """Pairwise return correlations with sample guards."""
    names = sorted(series)
    if len({len(v) for v in series.values()}) > 1:
        raise ExposureError("series length mismatch; align timestamps before calculation")
    rets = {n: returns_series(list(series[n])) for n in names}
    matrix: dict[str, dict[str, float | None]] = {}
    warnings: list[str] = []
    for a in names:
        matrix[a] = {}
        for b in names:
            if a == b:
                matrix[a][b] = 1.0
                continue
            m = _corr(rets[a], rets[b])
            matrix[a][b] = None if m.value is None else round(
                m.value, 6)
            if m.value is None and a < b:
                warnings.append(
                    f"{a}↔{b}: {m.unevaluable_reason}")
    return {
        "matrix": matrix,
        "warnings": warnings + ["Inputs must be aligned by timestamp by the caller; alignment is not verified."],
        "min_samples": 20,
        "disclaimer": "historical association only — correlations "
                      "are NOT stable and do not imply causation",
    }


def rolling_correlation_shift(
    a: Sequence[float], b: Sequence[float], *,
    recent: int = 20, prior: int = 60
) -> dict[str, Any]:
    """Detect changing relationships (recent vs prior window)."""
    ra, rb = returns_series(list(a)), returns_series(list(b))
    if len(ra) != len(rb):
        raise ExposureError("series length mismatch")
    if len(ra) < recent + prior:
        return {
            "comparable": False,
            "reason": f"need ≥ {recent + prior} paired returns, "
                      f"have {len(ra)}",
            "recent_corr": None, "prior_corr": None,
            "shift": None,
        }
    rec = _corr(ra[-recent:], rb[-recent:])
    pri = _corr(ra[-recent - prior:-recent],
                rb[-recent - prior:-recent])
    shift = None
    if rec.value is not None and pri.value is not None:
        shift = round(rec.value - pri.value, 6)
    warnings = []
    if shift is not None and abs(shift) > 0.4:
        warnings.append(
            f"correlation shifted {shift:+.2f} between prior and "
            "recent windows — relationship is NOT stable; do not "
            "extrapolate")
    return {
        "comparable": True,
        "recent_corr": rec.value, "prior_corr": pri.value,
        "shift": shift,
        "recent_window": recent, "prior_window": prior,
        "warnings": warnings,
        "disclaimer": "stability check — passing it does not make "
                      "future correlation certain",
    }


def concentration(weights: Mapping[str, Decimal | float]
                  ) -> dict[str, Any]:
    """Herfindahl-Hirschman index of portfolio weights."""
    vals = [float(v) for v in weights.values() if float(v) > 0]
    if not vals:
        return {"hhi": 0.0, "effective_positions": 0.0,
                "note": "no exposure"}
    total = sum(vals)
    if total <= 0:
        raise ExposureError("weights must sum > 0")
    norm = [v / total for v in vals]
    hhi = sum(w * w for w in norm)
    return {
        "hhi": round(hhi, 6),
        "effective_positions": round(1.0 / hhi, 4) if hhi else 0.0,
        "largest_weight": round(max(norm), 6),
        "note": "HHI 1/N = equal weight; 1.0 = single position",
    }


def exposure_breakdown(
    positions: Mapping[str, Mapping[str, Any]],
    metadata: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Sector/currency/asset-class exposure from ACTUAL metadata.

    Instruments without metadata are bucketed as ``unknown`` —
    exposure is never inferred.
    """
    meta = metadata or {}
    by_sector: dict[str, float] = {}
    by_currency: dict[str, float] = {}
    by_asset_class: dict[str, float] = {}
    unknown: list[str] = []
    for iid, pos in positions.items():
        mv = float(pos.get("market_value", 0) or 0)
        m = meta.get(iid)
        if not m:
            unknown.append(iid)
            for bucket in (by_sector, by_currency, by_asset_class):
                bucket["unknown"] = bucket.get("unknown", 0.0) + mv
            continue
        sector = str(m.get("sector") or "unknown")
        ccy = str(m.get("currency") or "unknown")
        ac = str(m.get("asset_class") or "unknown")
        by_sector[sector] = by_sector.get(sector, 0.0) + mv
        by_currency[ccy] = by_currency.get(ccy, 0.0) + mv
        by_asset_class[ac] = by_asset_class.get(ac, 0.0) + mv
    total = sum(by_asset_class.values())

    def _norm(d: dict[str, float]) -> dict[str, float]:
        if total <= 0:
            return {}
        return {k: round(v / total, 6) for k, v in
                sorted(d.items())}

    warnings = []
    if unknown:
        warnings.append(
            f"{len(unknown)} instrument(s) lack metadata — "
            "bucketed as unknown (not guessed): "
            + ", ".join(sorted(unknown)))
    return {
        "by_sector": _norm(by_sector),
        "by_currency": _norm(by_currency),
        "by_asset_class": _norm(by_asset_class),
        "unknown_instruments": sorted(unknown),
        "warnings": warnings,
        "disclaimer": "exposures from recorded metadata only",
    }
