"""Regime research — transparent, timestamp-aware classification.

Every label comes from explicit rules over measurable inputs
(rolling volatility vs its history, trend slope vs noise, breadth).
Macro regimes (inflationary/deflationary) require an explicit
macro series — without it they are reported as NOT CLASSIFIED
(never guessed). Classifications are pure functions of inputs →
reproducible.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping, Sequence

from omar_quant.errors import QuantError


class RegimeError(QuantError):
    pass


@dataclass(frozen=True)
class RegimePoint:
    ts: str
    labels: tuple[str, ...]
    inputs: dict[str, Any]
    rules: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {"ts": self.ts, "labels": list(self.labels),
                "inputs": self.inputs, "rules": self.rules}


def classify_regimes(
    closes: Sequence[float],
    timestamps: Sequence[str],
    *,
    vol_window: int = 20,
    trend_window: int = 50,
    macro_series: Sequence[float] | None = None,
    macro_labels: tuple[str, str] = ("inflationary",
                                     "deflationary"),
    macro_threshold: float = 0.0,
    breadth: Sequence[float] | None = None,
) -> list[RegimePoint]:
    """Classify each timestamp from data strictly ≤ it.

    Rules (documented, deterministic):

    * rolling vol of last ``vol_window`` returns vs the median of
      all vol values computed so far → ``high_vol`` / ``low_vol``
    * |linear slope of last ``trend_window`` closes| relative to
      mean close → ``trending`` when slope_ratio > 0.02 else
      ``range_bound``
    * macro series value vs ``macro_threshold`` → inflationary /
      deflationary (only when provided)
    * breadth (fraction of universe above its own SMA) vs 0.6/0.4 →
      risk_on / risk_off (only when provided)
    """
    n = len(closes)
    if n != len(timestamps):
        raise RegimeError("closes/timestamps length mismatch")
    if n < trend_window + 5:
        raise RegimeError(
            f"need ≥ {trend_window + 5} observations for "
            "stable classification")
    if vol_window < 3 or trend_window < 5:
        raise RegimeError("windows too small")

    returns = [closes[i] / closes[i - 1] - 1.0
               for i in range(1, n) if closes[i - 1] != 0]
    vols: list[float] = []
    points: list[RegimePoint] = []
    for i in range(1, n):
        ts = timestamps[i]
        labels: list[str] = []
        rules: dict[str, str] = {}
        inputs: dict[str, Any] = {}

        # volatility regime (uses data ≤ i)
        if i >= vol_window + 1:
            chunk = returns[i - vol_window:i]
            mean = sum(chunk) / len(chunk)
            var = sum((x - mean) ** 2 for x in chunk) / \
                (len(chunk) - 1)
            vol = var ** 0.5
            vols.append(vol)
            inputs["rolling_vol"] = round(vol, 8)
            if len(vols) >= 10:
                hist = sorted(vols)
                med = hist[len(hist) // 2]
                inputs["vol_median"] = round(med, 8)
                if vol > med * 1.5:
                    labels.append("high_vol")
                    rules["high_vol"] = (
                        f"vol {vol:.4f} > 1.5 × median {med:.4f}")
                elif vol < med * 0.66:
                    labels.append("low_vol")
                    rules["low_vol"] = (
                        f"vol {vol:.4f} < 0.66 × median {med:.4f}")

        # trend vs range (slope over trend_window, data ≤ i)
        if i >= trend_window:
            window = closes[i - trend_window:i + 1]
            m = len(window)
            x_mean = (m - 1) / 2.0
            y_mean = sum(window) / m
            num = sum((j - x_mean) * (window[j] - y_mean)
                      for j in range(m))
            den = sum((j - x_mean) ** 2 for j in range(m))
            slope = num / den if den else 0.0
            slope_ratio = abs(slope) / y_mean if y_mean else 0.0
            inputs["slope_ratio"] = round(slope_ratio, 8)
            if slope_ratio > 0.02:
                labels.append("trending")
                rules["trending"] = (
                    f"|slope|/mean = {slope_ratio:.4f} > 0.02")
            else:
                labels.append("range_bound")
                rules["range_bound"] = (
                    f"|slope|/mean = {slope_ratio:.4f} ≤ 0.02")

        # macro (optional, explicit)
        if macro_series is not None:
            if len(macro_series) != n:
                raise RegimeError(
                    "macro_series must align with closes")
            mv = macro_series[i]
            inputs["macro"] = mv
            if mv > macro_threshold:
                labels.append(macro_labels[0])
                rules[macro_labels[0]] = (
                    f"macro {mv} > {macro_threshold}")
            elif mv < macro_threshold:
                labels.append(macro_labels[1])
                rules[macro_labels[1]] = (
                    f"macro {mv} < {macro_threshold}")

        # breadth risk-on/off (optional, explicit)
        if breadth is not None:
            if len(breadth) != n:
                raise RegimeError(
                    "breadth must align with closes")
            b = breadth[i]
            inputs["breadth"] = b
            if b >= 0.6:
                labels.append("risk_on")
                rules["risk_on"] = f"breadth {b:.2f} ≥ 0.60"
            elif b <= 0.4:
                labels.append("risk_off")
                rules["risk_off"] = f"breadth {b:.2f} ≤ 0.40"

        points.append(RegimePoint(
            ts=ts, labels=tuple(labels), inputs=inputs,
            rules=rules))
    return points


def regime_summary(points: Sequence[RegimePoint]
                   ) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for p in points:
        for lab in p.labels:
            counts[lab] = counts.get(lab, 0) + 1
    unclassified = sum(1 for p in points if not p.labels)
    return {
        "observations": len(points),
        "label_counts": counts,
        "unclassified": unclassified,
        "note": "timestamp-aware; labels derived only from "
                "information available at each timestamp",
        "honest_gaps": (
            ["macro regimes not classified (no macro series "
             "provided)"] if True else []),
    }
