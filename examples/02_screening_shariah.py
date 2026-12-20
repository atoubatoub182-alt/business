#!/usr/bin/env python3
"""Offline example: composable screening (AND/OR/NOT) with
explainable PASS/FAIL/UNEVALUABLE + evidence-based Shariah.

Run from the repo root:  python3 examples/02_screening_shariah.py
"""

from __future__ import annotations

from _harness import ExampleStack, banner

from omar_research import (
    Criterion,
    CriterionGroup,
    GroupMatch,
    Screen,
)


def show(result, indent: str = "  ") -> None:
    tree = result.tree

    def walk(node, depth: int) -> None:
        pad = indent + "  " * depth
        if node.kind == "group":
            print(f"{pad}[{node.id.split(':')[-1]}] → "
                  f"{node.status.value}")
            for c in node.children:
                walk(c, depth + 1)
        else:
            print(f"{pad}{node.id}: {node.status.value} "
                  f"(observed={node.observed!r}, "
                  f"expected={node.expected!r})")
            print(f"{pad}  reason: {node.reason[:90]}")

    walk(tree, 0)


def main() -> int:
    with ExampleStack("data", "finance", "market", "research") as eng:
        screening = eng.get_service("research.screening")

        banner("composable screen: AND( OR(growth, momentum), NOT(flagged) )")
        screen = Screen(
            name="quality_momentum",
            root=CriterionGroup(match=GroupMatch.ALL, children=(
                CriterionGroup(match=GroupMatch.ANY, children=(
                    Criterion(id="growth", field="revenue_growth",
                              op="gt", value=0.10,
                              label="revenue growth > 10%"),
                    Criterion(id="momentum", field="price_momentum",
                              op="gt", value=0.05,
                              label="momentum > 5%"),
                )),
                CriterionGroup(match=GroupMatch.NOT, children=(
                    Criterion(id="flagged", field="watchlist_flag",
                              op="is_true", value=True,
                              label="on watchlist"),
                )),
            )))

        cases = {
            "passes (growth ok, not flagged)":
                {"revenue_growth": 0.18, "watchlist_flag": False},
            "fails (watchlisted)":
                {"revenue_growth": 0.18, "watchlist_flag": True},
            "unevaluable (growth missing)":
                {"watchlist_flag": False},
        }
        for label, values in cases.items():
            res = screening.evaluate(screen, values, subject_id=label)
            print(f"\n{label} → {res.status.value.upper()}")
            show(res)
            if res.status.value == "unevaluable":
                print(f"  missing inputs: {list(res.missing_inputs)}")

        banner("Shariah: missing evidence is NEVER 'compliant'")
        none = screening.shariah("example:subject")
        print(f"  no inputs   → {none.status.value} "
              f"(missing {len(none.missing_inputs)} ratios)")
        partial = screening.shariah("example:subject",
                                    inputs={"debt_to_assets": 0.20})
        print(f"  partial     → {partial.status.value}")
        full = screening.shariah("example:subject", inputs={
            "debt_to_assets": 0.20, "interest_income_ratio": 0.02,
            "non_permissible_revenue_ratio": 0.03,
            "liquid_assets_ratio": 0.12,
        })
        print(f"  all present → {full.status.value}")
        breach = screening.shariah("example:subject", inputs={
            "debt_to_assets": 0.55, "interest_income_ratio": 0.02,
            "non_permissible_revenue_ratio": 0.03,
            "liquid_assets_ratio": 0.12,
        })
        print(f"  breach      → {breach.status.value} "
              f"(threshold visible: "
              f"{breach.tree.children[0].expected})")
        assert none.status.value == "unevaluable"
        assert full.status.value == "pass"
        assert breach.status.value == "fail"

        banner("universe run with counts")
        out = screening.run(screen, ["a", "b", "c", "d"],
                            lambda s: {"a": {"revenue_growth": 0.2,
                                             "watchlist_flag": False},
                                       "b": {"revenue_growth": 0.01,
                                             "watchlist_flag": False},
                                       "c": {},
                                       "d": {"revenue_growth": 0.5,
                                             "watchlist_flag": True}}[s])
        print(f"  counts: {out['counts']}")
        print(f"  note: {out['note']}")

    banner("example complete")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
