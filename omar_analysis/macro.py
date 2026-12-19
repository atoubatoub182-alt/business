"""Macro intelligence — relationship classes kept strictly apart:

- OBSERVED:      raw aligned data points, no claim attached
- THEORETICAL:   mechanism-based expectation, never presented as data
- STATISTICAL:   computed from data (correlation etc.) with n,
                 method and explicit non-causation disclaimer
- HYPOTHESIS:    testable statement with a test plan, not yet tested
"""

from __future__ import annotations

from decimal import Decimal
from enum import Enum
from typing import Any, Sequence

from .errors import InsufficientDataError

D = Decimal


class RelationshipClass(str, Enum):
    OBSERVED = "observed"
    THEORETICAL = "theoretical"
    STATISTICAL = "statistical"
    HYPOTHESIS = "hypothesis"


class MacroService:
    MIN_OBSERVATIONS = 8          # below this: no statistical claim

    # ---------------------------------------------------------- observed
    def observe(self, name_a: str, series_a: Sequence[Any],
                name_b: str, series_b: Sequence[Any]
                ) -> dict[str, Any]:
        """Align two series positionally (no interpolation, no
        forecasting) and return the raw points as an OBSERVED
        relationship — no direction or causality claimed."""
        if len(series_a) != len(series_b):
            raise InsufficientDataError(
                "series lengths differ — refusing to align",
                context={"a": len(series_a), "b": len(series_b)})
        if not series_a:
            raise InsufficientDataError("empty series")
        points = [{"x": str(D(str(a))), "y": str(D(str(b)))}
                  for a, b in zip(series_a, series_b)]
        return {
            "class": RelationshipClass.OBSERVED.value,
            "series": [name_a, name_b],
            "n": len(points), "points": points,
            "claim": ("aligned observations only — no relationship "
                      "direction or causality is claimed"),
        }

    # -------------------------------------------------------- theoretical
    def theoretical(self, statement: str, *, mechanism: str,
                    direction: str = "unspecified",
                    expected_lag: str = "",
                    source_ref: str = "") -> dict[str, Any]:
        if not statement or not mechanism:
            raise ValueError(
                "theoretical relationship needs statement + mechanism")
        if direction not in ("positive", "negative", "unspecified"):
            raise ValueError("direction must be positive|negative"
                             "|unspecified")
        return {
            "class": RelationshipClass.THEORETICAL.value,
            "statement": statement, "mechanism": mechanism,
            "direction": direction, "expected_lag": expected_lag,
            "source_ref": source_ref,
            "claim": ("mechanism-based expectation — NOT an "
                      "observation; must not be reported as data"),
        }

    # -------------------------------------------------------- statistical
    def correlate(self, name_a: str, series_a: Sequence[Any],
                  name_b: str, series_b: Sequence[Any], *,
                  min_n: int | None = None) -> dict[str, Any]:
        """Pearson correlation as a STATISTICAL relationship.

        Requires n >= max(MIN_OBSERVATIONS, min_n) — below that an
        InsufficientDataError is raised instead of a number that
        would imply evidence."""
        if len(series_a) != len(series_b):
            raise InsufficientDataError("series lengths differ")
        n = len(series_a)
        need = max(self.MIN_OBSERVATIONS, min_n or 0)
        if n < need:
            raise InsufficientDataError(
                "not enough aligned observations for a statistical "
                "claim", context={"n": n, "required": need})
        xs = [D(str(v)) for v in series_a]
        ys = [D(str(v)) for v in series_b]
        mx = sum(xs) / n
        my = sum(ys) / n
        sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
        sxx = sum((x - mx) ** 2 for x in xs)
        syy = sum((y - my) ** 2 for y in ys)
        if sxx == 0 or syy == 0:
            raise InsufficientDataError(
                "zero variance in a series — correlation undefined",
                context={"series": name_a if sxx == 0 else name_b})
        r = (sxy / (sxx.sqrt() * syy.sqrt())).quantize(D("0.0001"))
        strength = (abs(r) >= D("0.7") and "strong"
                    or abs(r) >= D("0.4") and "moderate"
                    or abs(r) >= D("0.2") and "weak" or "negligible")
        return {
            "class": RelationshipClass.STATISTICAL.value,
            "method": "pearson_r", "n": n,
            "series": [name_a, name_b],
            "r": str(r),
            "r_squared": str((r * r).quantize(D("0.0001"))),
            "strength": strength,
            "claim": (f"sample correlation over n={n} aligned "
                      "points — association only; correlation is "
                      "not causation and no direction of causality "
                      "is asserted"),
        }

    # ---------------------------------------------------------- hypothesis
    def hypothesis(self, statement: str, *, test_plan: str,
                   observable: str, falsifier: str) -> dict[str, Any]:
        if not all((statement, test_plan, observable, falsifier)):
            raise ValueError(
                "hypothesis needs statement, test_plan, observable "
                "and falsifier")
        return {
            "class": RelationshipClass.HYPOTHESIS.value,
            "statement": statement, "test_plan": test_plan,
            "observable": observable, "falsifier": falsifier,
            "status": "untested",
            "claim": ("testable statement — NOT a finding; must "
                      "not be reported as established"),
        }

    # ---------------------------------------------------------- reporting
def relationship_class(obj: dict[str, Any]) -> RelationshipClass:
    try:
        return RelationshipClass(obj["class"])
    except (KeyError, ValueError) as exc:
        raise ValueError("object has no valid relationship class") \
            from exc
