"""Technical analysis — pure functions over provided series.

Rules: Decimal in/out, warm-up points are ``None`` (never NaN,
never back-filled), each output at index i depends only on inputs
0..i (no look-ahead), annualization and smoothing parameters are
explicit.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Sequence

from .errors import InsufficientDataError

D = Decimal


def _dec(series: Sequence[Any]) -> list[Decimal]:
    out: list[Decimal] = []
    for x in series:
        if isinstance(x, Decimal):
            out.append(x)
        else:
            out.append(D(str(x)))
    return out


class TechnicalService:
    def sma(self, closes: Sequence[Any], window: int) -> list[Decimal | None]:
        """Simple moving average; first window-1 values are None."""
        if window <= 0:
            raise ValueError("window must be positive")
        c = _dec(closes)
        out: list[Decimal | None] = [None] * len(c)
        if len(c) < window:
            return out
        running = sum(c[:window])
        out[window - 1] = (running / window).quantize(D("0.00000001"))
        for i in range(window, len(c)):
            running += c[i] - c[i - window]
            out[i] = (running / window).quantize(D("0.00000001"))
        return out

    def ema(self, closes: Sequence[Any], window: int) -> list[Decimal | None]:
        """Exponential MA seeded with the SMA of the first ``window``
        points; None during warm-up."""
        if window <= 0:
            raise ValueError("window must be positive")
        c = _dec(closes)
        out: list[Decimal | None] = [None] * len(c)
        if len(c) < window:
            return out
        k = D(2) / (window + 1)
        prev = sum(c[:window]) / window
        out[window - 1] = prev.quantize(D("0.00000001"))
        for i in range(window, len(c)):
            prev = c[i] * k + prev * (D(1) - k)
            out[i] = prev.quantize(D("0.00000001"))
        return out

    def rsi(self, closes: Sequence[Any], period: int = 14
            ) -> list[Decimal | None]:
        """Wilder RSI in [0, 100]; None for the first ``period``
        points (first value appears at index ``period``)."""
        if period <= 0:
            raise ValueError("period must be positive")
        c = _dec(closes)
        out: list[Decimal | None] = [None] * len(c)
        if len(c) <= period:
            return out
        gains = D(0)
        losses = D(0)
        for i in range(1, period + 1):
            diff = c[i] - c[i - 1]
            if diff >= 0:
                gains += diff
            else:
                losses -= diff
        avg_gain = gains / period
        avg_loss = losses / period
        out[period] = self._rsi_value(avg_gain, avg_loss)
        for i in range(period + 1, len(c)):
            diff = c[i] - c[i - 1]
            gain = diff if diff > 0 else D(0)
            loss = -diff if diff < 0 else D(0)
            avg_gain = (avg_gain * (period - 1) + gain) / period
            avg_loss = (avg_loss * (period - 1) + loss) / period
            out[i] = self._rsi_value(avg_gain, avg_loss)
        return out

    @staticmethod
    def _rsi_value(avg_gain: Decimal, avg_loss: Decimal) -> Decimal:
        if avg_loss == 0:
            return D(100)
        rs = avg_gain / avg_loss
        # RSI = 100 - 100/(1+RS) — computed with Decimal ln/exp
        val = D(100) - D(100) / (D(1) + rs)
        return val.quantize(D("0.0001"))

    def macd(self, closes: Sequence[Any], fast: int = 12,
             slow: int = 26, signal: int = 9
             ) -> tuple[list[Decimal | None], list[Decimal | None],
                        list[Decimal | None]]:
        """MACD line = EMA(fast) - EMA(slow); signal = EMA of the
        MACD line (itself warm-up'd); histogram = macd - signal."""
        if not 0 < fast < slow:
            raise ValueError("need 0 < fast < slow")
        ef = self.ema(closes, fast)
        es = self.ema(closes, slow)
        macd_line: list[Decimal | None] = [
            (a - b).quantize(D("0.00000001")) if a is not None
            and b is not None else None
            for a, b in zip(ef, es)]
        # signal EMA over defined macd values only
        defined_idx = [i for i, v in enumerate(macd_line) if v is not None]
        signal_line: list[Decimal | None] = [None] * len(closes)
        hist: list[Decimal | None] = [None] * len(closes)
        if len(defined_idx) >= signal:
            seed = [macd_line[i] for i in defined_idx[:signal]]
            sig = sum(seed) / signal
            first = defined_idx[signal - 1]
            signal_line[first] = sig.quantize(D("0.00000001"))
            k = D(2) / (signal + 1)
            for i in defined_idx[signal:]:
                sig = macd_line[i] * k + sig * (D(1) - k)
                signal_line[i] = sig.quantize(D("0.00000001"))
            for i in range(len(closes)):
                if macd_line[i] is not None and signal_line[i] is not None:
                    hist[i] = (macd_line[i] - signal_line[i]).quantize(
                        D("0.00000001"))
        return macd_line, signal_line, hist

    def bollinger(self, closes: Sequence[Any], window: int = 20,
                  num_std: Decimal | int | float = 2
                  ) -> dict[str, list[Decimal | None]]:
        """Bollinger middle (SMA), upper/lower = mid ± k·population
        stdev (None during warm-up)."""
        c = _dec(closes)
        mid = self.sma(c, window)
        upper: list[Decimal | None] = [None] * len(c)
        lower: list[Decimal | None] = [None] * len(c)
        width: list[Decimal | None] = [None] * len(c)
        k = D(str(num_std))
        for i in range(window - 1, len(c)):
            chunk = c[i - window + 1:i + 1]
            m = mid[i]
            if m is None:
                continue
            var = sum((x - m) ** 2 for x in chunk) / window
            sd = var.sqrt()
            upper[i] = (m + k * sd).quantize(D("0.00000001"))
            lower[i] = (m - k * sd).quantize(D("0.00000001"))
            width[i] = (upper[i] - lower[i]).quantize(D("0.00000001"))
        return {"middle": mid, "upper": upper, "lower": lower,
                "width": width}

    def atr(self, highs: Sequence[Any], lows: Sequence[Any],
            closes: Sequence[Any], period: int = 14
            ) -> list[Decimal | None]:
        """Average True Range (Wilder smoothing); None during warm-up."""
        if not (len(highs) == len(lows) == len(closes)):
            raise InsufficientDataError(
                "highs/lows/closes must have equal length")
        h, l, c = _dec(highs), _dec(lows), _dec(closes)
        n = len(h)
        out: list[Decimal | None] = [None] * n
        if n < period + 1:
            return out
        trs: list[Decimal] = [h[0] - l[0]]
        for i in range(1, n):
            trs.append(max(h[i] - l[i],
                           abs(h[i] - c[i - 1]),
                           abs(l[i] - c[i - 1])))
        atr = sum(trs[1:period + 1]) / period
        out[period] = atr.quantize(D("0.00000001"))
        for i in range(period + 1, n):
            atr = (atr * (period - 1) + trs[i]) / period
            out[i] = atr.quantize(D("0.00000001"))
        return out

    def rolling_volatility(self, closes: Sequence[Any], window: int = 20,
                           annualization: int = 252
                           ) -> list[Decimal | None]:
        """Sample stdev of simple returns over ``window``, annualized
        by sqrt(annualization); None during warm-up."""
        c = _dec(closes)
        out: list[Decimal | None] = [None] * len(c)
        if len(c) < window + 1:
            return out
        rets: list[Decimal] = []
        for i in range(1, len(c)):
            if c[i - 1] == 0:
                rets.append(D(0))
            else:
                rets.append((c[i] - c[i - 1]) / c[i - 1])
        for i in range(window, len(rets) + 1):
            chunk = rets[i - window:i]
            mean = sum(chunk) / window
            var = sum((x - mean) ** 2 for x in chunk) / (window - 1)
            sd = var.sqrt()
            ann = (sd * D(str(annualization ** 0.5)))
            out[i] = ann.quantize(D("0.00000001"))
        return out

    # ------------------------------------------------------ convenience
    def analyze(self, bars: Sequence[Any], *, rsi_period: int = 14,
                sma_window: int = 20) -> dict[str, Any]:
        """Full indicator set over Bar-like objects (needs .close,
        .high, .low). Returns warm-up info per indicator."""
        closes = [b.close for b in bars]
        highs = [b.high for b in bars]
        lows = [b.low for b in bars]
        rsi = self.rsi(closes, rsi_period)
        sma = self.sma(closes, sma_window)
        macd_l, sig_l, hist = self.macd(closes)
        vol = self.rolling_volatility(closes)
        defined = lambda seq: sum(1 for x in seq if x is not None)  # noqa: E731
        return {
            "points": len(closes),
            "sma": {"window": sma_window, "values": sma,
                    "warmup_points": sma_window - 1},
            "rsi": {"period": rsi_period, "values": rsi,
                    "warmup_points": rsi_period},
            "macd": {"values": macd_l, "signal": sig_l,
                     "histogram": hist,
                     "warmup_points": 26 + 9 - 1},
            "volatility": {"values": vol, "window": 20,
                           "annualization": 252,
                           "warmup_points": 21},
            "coverage": {
                "sma": defined(sma), "rsi": defined(rsi),
                "macd": defined(macd_l), "volatility": defined(vol)},
            "no_lookahead": True,
            "notes": ("warm-up points are None (not zero, not "
                      "back-filled); each value depends only on "
                      "prior and current observations"),
        }
