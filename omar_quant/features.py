"""Feature engine — versioned, causal, warm-up-aware.

Delegates every indicator to Phase 2's ``analysis.technical`` (no
duplicate indicator implementations). Features are computed
left-to-right over the fetched series, so past values never depend
on future bars; warm-up positions are ``None`` with
``warmup=True`` (never backfilled).

Caching is correct-by-construction: the cache key contains a
fingerprint of the exact input rows (ts/OHLCV) plus the definitions'
fingerprints — any correction, addition or definition change misses
the cache (LRU-bounded).
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from decimal import Decimal
from typing import Any, Mapping, Sequence

from omar_quant.errors import FeatureError
from omar_quant.expressions import (Node, calls_used, materialise,
                                    parse)
from omar_quant.types import FeatureDef, FeatureValue

D = Decimal

FEATURE_KINDS = frozenset({
    "sma", "ema", "rsi", "macd_hist", "atr", "bb_pos",
    "volatility", "return", "volume_sma", "range_pos",
})

# kind -> required params (validated)
_REQUIRED_PARAMS: dict[str, tuple[str, ...]] = {
    "sma": ("window",), "ema": ("window",), "rsi": ("period",),
    "macd_hist": (), "atr": ("period",),
    "bb_pos": ("window",), "volatility": ("window",),
    "return": ("window",), "volume_sma": ("window",),
    "range_pos": ("window",),
}

_CACHE_MAX = 64


class FeatureService:
    """Compute feature rows for instruments over historical bars."""

    ENGINE_VERSION = "p3-f1"

    def __init__(self, bars: Any, technical: Any) -> None:
        self._bars = bars
        self._tech = technical
        self._cache: OrderedDict[tuple[Any, ...],
                                 list[FeatureValue]] = OrderedDict()

    # ------------------------------------------------------- public
    def validate_def(self, d: FeatureDef) -> None:
        if d.kind not in FEATURE_KINDS:
            raise FeatureError(
                f"unknown feature kind {d.kind!r}",
                context={"allowed": sorted(FEATURE_KINDS)})
        for p in _REQUIRED_PARAMS[d.kind]:
            if p not in d.params:
                raise FeatureError(
                    f"{d.kind} requires param {p!r}")
        window = d.params.get("window") or d.params.get("period")
        if window is not None:
            w = int(window)
            if w < 1 or w > 500:
                raise FeatureError(
                    f"window {w} outside [1, 500]")

    def compute(self, instrument_id: str,
                defs: Sequence[FeatureDef], *,
                interval: str = "1d", start: str = "",
                end: str = "", limit: int = 500
                ) -> list[FeatureValue]:
        """Feature values aligned to bar timestamps (ascending)."""
        if not defs:
            return []
        for d in defs:
            self.validate_def(d)
        bars = self._fetch(instrument_id, interval, start, end, limit)
        if not bars:
            return []
        fp = self._rows_fingerprint(bars)
        key = (instrument_id, interval, fp,
               tuple(d.fingerprint for d in defs), self.ENGINE_VERSION)
        hit = self._cache.get(key)
        if hit is not None:
            self._cache.move_to_end(key)
            return list(hit)
        out = self._compute_uncached(instrument_id, bars, defs)
        self._cache[key] = list(out)
        while len(self._cache) > _CACHE_MAX:
            self._cache.popitem(last=False)
        return out

    def rows(self, instrument_id: str,
             defs: Sequence[FeatureDef], *,
             interval: str = "1d", start: str = "",
             end: str = "", limit: int = 500
             ) -> list[dict[str, Any]]:
        """Evaluation rows: market fields + feature values per bar.

        Every row contains only information available at (and up to)
        that bar's timestamp — warm-up features are None.
        """
        bars = self._fetch(instrument_id, interval, start, end, limit)
        values = self.compute(instrument_id, defs, interval=interval,
                              start=start, end=end, limit=limit)
        by_ts: dict[str, dict[str, FeatureValue]] = {}
        for v in values:
            by_ts.setdefault(v.ts, {})[v.feature] = v
        out: list[dict[str, Any]] = []
        for b in bars:
            row: dict[str, Any] = {
                "open": D(str(b.open)), "high": D(str(b.high)),
                "low": D(str(b.low)), "close": D(str(b.close)),
                "volume": D(str(b.volume)),
                "ts": b.ts, "instrument_id": instrument_id,
            }
            fv = by_ts.get(b.ts, {})
            for d in defs:
                v = fv.get(d.name)
                row[d.name] = v.value if v is not None else None
            out.append(row)
        return out

    def rows_from_bars(self, instrument_id: str, bars: Sequence[Any],
                       defs: Sequence[FeatureDef]) -> list[dict[str, Any]]:
        """Compute directly from caller-supplied bars, without refetch or cache.

        This is useful when a simulator must use the same price observations
        for features and valuation. It does not prove bar availability or
        price-adjustment metadata; callers must validate those separately.
        """
        if len(bars) > 5000:
            raise FeatureError("bar input exceeds 5000 observations")
        if any(b.instrument_id != instrument_id for b in bars):
            raise FeatureError("bar instrument does not match feature instrument")
        if any(bars[i - 1].ts >= bars[i].ts for i in range(1, len(bars))):
            raise FeatureError("feature bars must have strictly increasing timestamps")
        for definition in defs:
            self.validate_def(definition)
        values = self._compute_uncached(instrument_id, bars, defs) if defs else []
        by_ts: dict[str, dict[str, FeatureValue]] = {}
        for value in values:
            by_ts.setdefault(value.ts, {})[value.feature] = value
        rows = []
        for bar in bars:
            row = {"open": D(str(bar.open)), "high": D(str(bar.high)),
                   "low": D(str(bar.low)), "close": D(str(bar.close)),
                   "volume": D(str(bar.volume)), "ts": bar.ts,
                   "instrument_id": instrument_id}
            for definition in defs:
                value = by_ts.get(bar.ts, {}).get(definition.name)
                row[definition.name] = value.value if value is not None else None
            rows.append(row)
        return rows

    def defs_for_expression(self, expr_src: str) -> list[FeatureDef]:
        """Materialise an expression's function calls into the
        FeatureDefs needed to evaluate it (validated)."""
        ast = parse(expr_src)
        materialise(ast)  # validates call shapes
        defs: list[FeatureDef] = []
        for name, args in calls_used(ast):
            defs.extend(self._call_defs(name, args))
        return defs

    def eval_rows(self, instrument_id: str, expr_src: str, *,
                  interval: str = "1d", start: str = "",
                  end: str = "", limit: int = 500
                  ) -> list[dict[str, Any]]:
        """Rows ready for expression evaluation (fields materialised)."""
        defs = self.defs_for_expression(expr_src)
        return self.rows(instrument_id, defs, interval=interval,
                         start=start, end=end, limit=limit)

    def cache_stats(self) -> dict[str, Any]:
        return {"entries": len(self._cache), "max": _CACHE_MAX,
                "engine_version": self.ENGINE_VERSION}

    # ------------------------------------------------------ internals
    def _fetch(self, instrument_id: str, interval: str,
               start: str, end: str, limit: int) -> list[Any]:
        if limit < 1 or limit > 5_000:
            raise FeatureError("limit outside [1, 5000]")
        return self._bars.get_range(
            instrument_id, interval=interval, start=start, end=end,
            limit=limit, ascending=True)

    @staticmethod
    def _rows_fingerprint(bars: Sequence[Any]) -> str:
        h = hashlib.sha256()
        for b in bars:
            h.update(f"{b.ts}|{b.open}|{b.high}|{b.low}|{b.close}|"
                     f"{b.volume}\n".encode())
        return h.hexdigest()[:24]

    def _call_defs(self, name: str, args: Sequence[Node]
                   ) -> list[FeatureDef]:
        from omar_quant.expressions import call_feature_name
        fname = call_feature_name(name, args)
        params: dict[str, Any] = {}
        if name in ("sma", "ema", "rsi", "volatility", "return",
                    "range_pos"):
            series = args[0].value
            window = int(args[1].value)
            key = "period" if name == "rsi" else "window"
            params = {"series": series, key: window}
            kind = name
        elif name == "atr":
            params = {"high": str(args[0].value),
                      "low": str(args[1].value),
                      "close": str(args[2].value),
                      "period": int(args[3].value)}
            kind = "atr"
        else:
            raise FeatureError(f"unsupported call {name!r}")
        return [FeatureDef(name=fname, kind=kind, params=params)]

    def _compute_uncached(self, instrument_id: str, bars: Sequence[Any],
                          defs: Sequence[FeatureDef]
                          ) -> list[FeatureValue]:
        closes = [b.close for b in bars]
        highs = [b.high for b in bars]
        lows = [b.low for b in bars]
        volumes = [b.volume for b in bars]
        series_map = {"close": closes, "high": highs, "low": lows,
                      "open": [b.open for b in bars],
                      "volume": volumes}
        out: list[FeatureValue] = []
        for d in defs:
            kind = d.kind
            try:
                if kind == "sma":
                    src = series_map.get(str(d.params.get("series",
                                                         "close")))
                    if src is None:
                        raise FeatureError(
                            f"unknown series {d.params.get('series')!r}")
                    vals = self._tech.sma(src, int(d.params["window"]))
                elif kind == "ema":
                    src = series_map[str(d.params.get("series",
                                                      "close"))]
                    vals = self._tech.ema(src, int(d.params["window"]))
                elif kind == "rsi":
                    src = series_map[str(d.params.get("series",
                                                      "close"))]
                    vals = self._tech.rsi(src,
                                          int(d.params["period"]))
                elif kind == "macd_hist":
                    _, _, vals = self._tech.macd(closes)
                elif kind == "atr":
                    vals = self._tech.atr(highs, lows, closes,
                                          int(d.params["period"]))
                elif kind == "bb_pos":
                    bb = self._tech.bollinger(
                        closes, int(d.params["window"]))
                    vals = []
                    for i in range(len(closes)):
                        u, l = bb["upper"][i], bb["lower"][i]
                        c = D(str(closes[i]))
                        if u is None or l is None or u == l:
                            vals.append(None)
                        else:
                            vals.append(((c - l) / (u - l))
                                        .quantize(D("0.00000001")))
                elif kind == "volatility":
                    vals = self._tech.rolling_volatility(
                        closes, int(d.params["window"]))
                elif kind == "return":
                    w = int(d.params["window"])
                    vals = [None] * len(closes)
                    for i in range(w, len(closes)):
                        prev = closes[i - w]
                        if prev == 0:
                            vals[i] = None
                        else:
                            vals[i] = (
                                (closes[i] - prev) / prev
                            ).quantize(D("0.00000001"))
                elif kind == "volume_sma":
                    w = int(d.params["window"])
                    vals = self._tech.sma(volumes, w)
                elif kind == "range_pos":
                    w = int(d.params["window"])
                    vals = [None] * len(closes)
                    for i in range(w - 1, len(closes)):
                        hh = max(highs[i - w + 1:i + 1])
                        ll = min(lows[i - w + 1:i + 1])
                        if hh == ll:
                            vals[i] = None
                        else:
                            vals[i] = (
                                (closes[i] - ll) / (hh - ll)
                            ).quantize(D("0.00000001"))
                else:  # pragma: no cover - validate_def guards
                    raise FeatureError(f"unhandled kind {kind!r}")
            except FeatureError:
                raise
            except Exception as exc:
                raise FeatureError(
                    f"feature {d.name!r} failed: {exc}",
                    context={"kind": kind}) from None
            warm = _warmup_len(d)
            for i, b in enumerate(bars):
                v = vals[i] if i < len(vals) else None
                if v is None:
                    out.append(FeatureValue(
                        instrument_id=instrument_id, feature=d.name,
                        ts=b.ts, value=None,
                        warmup=i < warm,
                        missing_reason="warm-up" if i < warm
                        else "indicator undefined"))
                else:
                    out.append(FeatureValue(
                        instrument_id=instrument_id, feature=d.name,
                        ts=b.ts, value=D(str(v))))
        return out


def _warmup_len(d: FeatureDef) -> int:
    w = d.params.get("window") or d.params.get("period")
    if w is None:
        # macd_hist default warm-up ≈ slow(26) + signal(9)
        return 35 if d.kind == "macd_hist" else 0
    return int(w)
