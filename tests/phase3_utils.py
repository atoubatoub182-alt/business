"""Shared Phase 3 test harness — offline, deterministic, temp SQLite.

Builds on the Phase 2 stack helpers; adds the four Phase 3 modules
(``quant``, ``backtest``, ``experiments``, ``paper``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from omar_core import CoreEngine, Module

from phase2_utils import AI_CFG, BG_FAST, sample_bars, wait_until

__all__ = ["AI_CFG", "BG_FAST", "sample_bars", "wait_until",
           "make_qstack", "service"]


def _module(name: str) -> Module:
    if name == "quant":
        from omar_quant import QuantModule
        return QuantModule()
    if name == "backtest":
        from omar_backtest import BacktestModule
        return BacktestModule()
    if name == "experiments":
        from omar_experiments import ExperimentsModule
        return ExperimentsModule()
    if name == "paper":
        from omar_paper import PaperModule
        return PaperModule()
    from phase2_utils import _module as p2
    return p2(name)


_IDS = {
    "data": "data.infrastructure", "evidence": "evidence.truth",
    "memory": "memory.knowledge", "acquire": "data.acquisition",
    "ai": "ai.intelligence", "background": "background",
    "finance": "finance.core", "market": "market.data",
    "analysis": "analysis.engine", "news": "news.intelligence",
    "research": "research.engine",
    "intelligence": "intelligence.research",
    "quant": "quant.foundation", "backtest": "backtest.engine",
    "experiments": "experiments.research",
    "paper": "paper.trading",
}

_ORDER = ["data", "evidence", "memory", "acquire", "ai", "background",
          "finance", "market", "analysis", "news", "research",
          "intelligence", "quant", "backtest", "experiments",
          "paper"]


def make_qstack(tmp_path: Path,
                names: Iterable[str] = ("data", "finance", "market",
                                        "analysis", "quant"),
                *, start: bool = True, **over: Any
                ) -> tuple[CoreEngine, dict]:
    """Engine with Phase 1/2/3 modules in dependency order."""
    names = tuple(names)
    cfg: dict[str, Any] = {"modules": {}}
    cfg["modules"]["data.infrastructure"] = {
        "database": {"path": str(tmp_path / "phase3.sqlite3")},
        "storage": {"root": str(tmp_path / "storage")},
        "backup": {"dir": str(tmp_path / "backups")},
    }
    if "evidence" in names or "memory" in names:
        cfg["modules"]["evidence.truth"] = {}
    if "memory" in names:
        cfg["modules"]["memory.knowledge"] = {}
    if "acquire" in names:
        cfg["modules"]["data.acquisition"] = {}
    if "ai" in names:
        cfg["modules"]["ai.intelligence"] = dict(AI_CFG)
    if "background" in names:
        cfg["modules"]["background"] = dict(BG_FAST)
    for n in names:
        if n in ("data", "evidence", "memory", "acquire", "ai",
                 "background"):
            continue
        cfg["modules"][_IDS[n]] = dict(over.get(n, {}))
    engine = CoreEngine(cfg)
    instances: dict[str, Module] = {}
    for n in sorted(names, key=_ORDER.index):
        mod = _module(n)
        engine.register_module(mod)
        instances[n] = mod
    if start:
        engine.start()
    return engine, instances


def service(engine: CoreEngine, name: str) -> Any:
    return engine.get_service(name)
