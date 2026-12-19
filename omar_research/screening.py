"""Composable screening — AND/OR/NOT trees with explainable
PASS / FAIL / UNEVALUABLE outcomes.

Rules:
- a missing input makes the criterion UNEVALUABLE (never a silent
  FAIL, never a silent PASS);
- every result carries the observed value, the expected threshold
  and a human-readable reason;
- Shariah screening is evidence-based: ratios come from explicit
  inputs or evidence claims — absence of evidence is UNEVALUABLE,
  never 'compliant'.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from .types import (
    Criterion,
    CriterionGroup,
    CriterionResult,
    CriterionStatus,
    GroupMatch,
    ScreenResult,
)

#: Default Shariah thresholds — configurable, documented, sourced
#: as "configurable default inspired by AAOIFI-style screens; the
#: operator must confirm the standard they follow".
SHARIAH_DEFAULT_THRESHOLDS: dict[str, dict[str, Any]] = {
    "debt_to_assets": {
        "max": 0.30,
        "rationale": "interest-bearing debt must stay below 30% "
                     "of assets",
    },
    "interest_income_ratio": {
        "max": 0.05,
        "rationale": "interest income below 5% of total income",
    },
    "non_permissible_revenue_ratio": {
        "max": 0.05,
        "rationale": "non-permissible revenue below 5% of total",
    },
    "liquid_assets_ratio": {
        "max": 0.30,
        "rationale": "liquid (interest-bearing) assets below 30%",
    },
}
SHARIAH_SOURCE = ("configurable defaults inspired by AAOIFI-style "
                  "screens — not a fatwa; operator must confirm "
                  "the standard applied")


def _observe(values: Mapping[str, Any], field: str
             ) -> tuple[bool, Any]:
    if field not in values:
        return False, None
    v = values[field]
    if v is None:
        return False, None
    return True, v


def _compare(op: str, observed: Any, expected: Any) -> bool:
    if op == "eq":
        return observed == expected
    if op == "ne":
        return observed != expected
    if op == "gt":
        return observed > expected
    if op == "gte":
        return observed >= expected
    if op == "lt":
        return observed < expected
    if op == "lte":
        return observed <= expected
    if op == "in":
        return observed in expected
    if op == "between":
        lo, hi = expected
        return lo <= observed <= hi
    if op == "is_true":
        return bool(observed)
    if op == "is_false":
        return not bool(observed)
    raise ValueError(f"unknown operator {op!r}")


def evaluate(node: Any, values: Mapping[str, Any], *,
             screen_name: str = "", subject_id: str = "",
             evidence_refs: Sequence[str] = ()) -> ScreenResult:
    """Evaluate a Criterion or CriterionGroup tree against
    ``values`` (missing keys → UNEVALUABLE)."""
    root = _eval_node(node, values, path="root")
    missing = sorted(_collect_missing(root))
    return ScreenResult(
        screen_name=screen_name or "adhoc",
        subject_id=subject_id, status=root.status, tree=root,
        evidence_refs=tuple(evidence_refs),
        missing_inputs=tuple(missing))


def _eval_node(node: Any, values: Mapping[str, Any], *,
               path: str) -> CriterionResult:
    if isinstance(node, Criterion):
        present, observed = _observe(values, node.field)
        if not present:
            return CriterionResult(
                id=node.id, status=CriterionStatus.UNEVALUABLE,
                kind="criterion", field=node.field, op=node.op,
                expected=node.value, observed=None,
                label=node.label,
                reason=(f"input '{node.field}' missing — "
                        "cannot evaluate (not treated as pass "
                        "or fail)"))
        try:
            ok = _compare(node.op, observed, node.value)
        except TypeError as exc:
            return CriterionResult(
                id=node.id, status=CriterionStatus.UNEVALUABLE,
                kind="criterion", field=node.field, op=node.op,
                expected=node.value, observed=observed,
                label=node.label,
                reason=f"incomparable values: {exc}")
        return CriterionResult(
            id=node.id,
            status=CriterionStatus.PASS if ok
            else CriterionStatus.FAIL,
            kind="criterion", field=node.field, op=node.op,
            expected=node.value, observed=observed,
            label=node.label,
            reason=(f"observed {observed!r} "
                    f"{'satisfies' if ok else 'violates'} "
                    f"{node.describe()}"))

    if isinstance(node, CriterionGroup):
        child_results = tuple(
            _eval_node(c, values, path=f"{path}/{i}")
            for i, c in enumerate(node.children))
        statuses = [c.status for c in child_results]
        match = node.match
        if match is GroupMatch.ALL:
            if CriterionStatus.FAIL in statuses:
                st = CriterionStatus.FAIL
            elif CriterionStatus.UNEVALUABLE in statuses:
                st = CriterionStatus.UNEVALUABLE
            else:
                st = CriterionStatus.PASS
            reason = f"AND over {len(child_results)} children"
        elif match is GroupMatch.ANY:
            if CriterionStatus.PASS in statuses:
                st = CriterionStatus.PASS
            elif CriterionStatus.UNEVALUABLE in statuses:
                st = CriterionStatus.UNEVALUABLE
            else:
                st = CriterionStatus.FAIL
            reason = f"OR over {len(child_results)} children"
        elif match is GroupMatch.NOT:
            if len(child_results) != 1:
                raise ValueError("NOT group requires exactly one child")
            child = child_results[0]
            st = {CriterionStatus.PASS: CriterionStatus.FAIL,
                  CriterionStatus.FAIL: CriterionStatus.PASS,
                  CriterionStatus.UNEVALUABLE:
                      CriterionStatus.UNEVALUABLE}[child.status]
            reason = "NOT inverts the child result"
        else:  # pragma: no cover
            raise ValueError(f"unknown match {match!r}")
        return CriterionResult(
            id=f"{path}:{match.value}", status=st, kind="group",
            label=node.label, reason=reason,
            children=child_results)

    raise TypeError(f"unsupported screening node: {type(node)!r}")


def _collect_missing(result: CriterionResult) -> set[str]:
    out: set[str] = set()
    if (result.kind == "criterion"
            and result.status is CriterionStatus.UNEVALUABLE
            and result.observed is None and result.field):
        out.add(result.field)
    for c in result.children:
        out |= _collect_missing(c)
    return out


# --------------------------------------------------------------- screening
@dataclass(frozen=True)
class Screen:
    name: str
    root: Any                     # Criterion | CriterionGroup


class ScreeningService:
    def evaluate(self, screen: Screen, values: Mapping[str, Any], *,
                 subject_id: str = "",
                 evidence_refs: Sequence[str] = ()) -> ScreenResult:
        return evaluate(screen.root, values,
                        screen_name=screen.name,
                        subject_id=subject_id,
                        evidence_refs=evidence_refs)

    def run(self, screen: Screen,
            universe: Sequence[str],
            values_provider: Callable[[str], Mapping[str, Any]],
            *, evidence_provider: Callable[[str], Sequence[str]]
            | None = None) -> dict[str, Any]:
        """Screen a universe; per-subject explainable results plus
        pass/fail/unevaluable counts."""
        results: list[ScreenResult] = []
        for subject in universe:
            try:
                values = values_provider(subject)
            except Exception as exc:          # noqa: BLE001
                values = {}
                err = f"{type(exc).__name__}: {exc}"
            else:
                err = ""
            refs = (evidence_provider(subject)
                    if evidence_provider else ())
            res = self.evaluate(screen, values, subject_id=subject,
                                evidence_refs=refs or ())
            if err:
                # provider failure is surfaced, not swallowed
                res.missing_inputs = tuple(sorted(
                    set(res.missing_inputs) | {f"provider:{err}"}))
            results.append(res)
        counts = {"pass": 0, "fail": 0, "unevaluable": 0}
        for r in results:
            counts[r.status.value] += 1
        return {
            "screen": screen.name,
            "universe_size": len(universe),
            "counts": counts,
            "results": [r.as_dict() for r in results],
            "note": ("unevaluable means inputs were missing — "
                     "subjects are NOT counted as failures"),
        }

    # ------------------------------------------------------------ shariah
    def shariah(self, subject_id: str, *,
                inputs: Mapping[str, Any] | None = None,
                claims: Any | None = None,
                thresholds: Mapping[str, Mapping[str, Any]] | None = None
                ) -> ScreenResult:
        """Evidence-based Shariah screen.

        ``inputs`` explicit, or derived from evidence claims
        (category=shariah, extraction.ratio + value). Any missing
        ratio → UNEVALUABLE; a compliant verdict is only ever
        produced when every threshold input is present."""
        th = dict(thresholds or SHARIAH_DEFAULT_THRESHOLDS)
        ratios: dict[str, Any] = {}
        evidence_refs: list[str] = []
        if inputs:
            ratios.update({k: v for k, v in inputs.items()})
        if claims is not None:
            try:
                rows = claims.list(subject=subject_id,
                                   category="shariah")
            except Exception:                 # noqa: BLE001
                rows = []
            for c in rows:
                ext = (getattr(c, "extraction", None) or {})
                name = ext.get("ratio")
                val = ext.get("value")
                if name and val is not None:
                    ratios.setdefault(name, val)
                cid = getattr(c, "claim_id", "") or \
                    getattr(c, "id", "")
                if cid:
                    evidence_refs.append(cid)
        children = tuple(
            Criterion(
                id=f"shariah:{name}",
                field=name, op="lte", value=float(spec["max"]),
                label=spec.get("rationale", name))
            for name, spec in th.items())
        root = CriterionGroup(match=GroupMatch.ALL,
                              children=children,
                              label="shariah thresholds")
        return evaluate(root, ratios, screen_name="shariah",
                        subject_id=subject_id,
                        evidence_refs=evidence_refs)
