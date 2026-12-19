"""Shared Phase 2 test harness — offline, deterministic, temp SQLite.

Stacks compose Phase 1 modules exactly as production does; nothing is
mocked except provider traffic (the ``mock`` provider ships in
``omar_acquire``).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Iterable

from omar_core import CoreEngine, Module

AI_CFG: dict[str, Any] = {
    "providers": [{"id": "mock", "kind": "mock",
                   "models": ["mock-economy", "mock-standard",
                              "mock-premium"]}],
    "model_tiers": {"mock-economy": "economy",
                    "mock-standard": "standard",
                    "mock-premium": "premium"},
    "retry": {"max_attempts": 3, "base_delay": 0.0,
              "max_delay": 0.0, "jitter": 0.0},
}

BG_FAST: dict[str, Any] = {
    "tick_interval_seconds": 0.01,
    "outbox_poll_seconds": 0.05,
    "scheduler_tick_seconds": 0.05,
    "outbox_batch_size": 50,
}


def _module(name: str) -> Module:
    if name == "data":
        from omar_data import DataInfrastructureModule
        return DataInfrastructureModule()
    if name == "evidence":
        from omar_evidence import EvidenceTruthModule
        return EvidenceTruthModule()
    if name == "memory":
        from omar_memory import MemoryKnowledgeModule
        return MemoryKnowledgeModule()
    if name == "acquire":
        from omar_acquire import DataAcquisitionModule
        return DataAcquisitionModule()
    if name == "ai":
        from omar_ai import AIIntelligenceModule
        return AIIntelligenceModule()
    if name == "background":
        from omar_background import BackgroundModule
        return BackgroundModule()
    if name == "finance":
        from omar_finance import FinanceModule
        return FinanceModule()
    if name == "market":
        from omar_market import MarketModule
        return MarketModule()
    if name == "analysis":
        from omar_analysis import AnalysisModule
        return AnalysisModule()
    if name == "news":
        from omar_news import NewsModule
        return NewsModule()
    if name == "research":
        from omar_research import ResearchModule
        return ResearchModule()
    if name == "intelligence":
        from omar_intelligence import IntelligenceModule
        return IntelligenceModule()
    raise KeyError(name)


def make_stack(tmp_path: Path, names: Iterable[str] = ("data", "finance"),
               *, start: bool = True, **over: Any) -> tuple[CoreEngine, dict]:
    """Build an engine with the requested modules; returns (engine, map)
    where map[name] is the registered module instance."""
    names = tuple(names)
    cfg: dict[str, Any] = {"modules": {}}
    cfg["modules"]["data.infrastructure"] = {
        "database": {"path": str(tmp_path / "phase2.sqlite3")},
        "storage": {"root": str(tmp_path / "storage")},
        "backup": {"dir": str(tmp_path / "backups")},
    }
    ids = {
        "data": "data.infrastructure", "evidence": "evidence.truth",
        "memory": "memory.knowledge", "acquire": "data.acquisition",
        "ai": "ai.intelligence", "background": "background",
        "finance": "finance.core", "market": "market.data",
        "analysis": "analysis.engine", "news": "news.intelligence",
        "research": "research.engine",
        "intelligence": "intelligence.research",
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
        cfg["modules"][ids[n]] = dict(over.get(n, {}))
    engine = CoreEngine(cfg)
    instances: dict[str, Module] = {}
    # register in dependency-friendly order (engine also sorts)
    order = ["data", "evidence", "memory", "acquire", "ai",
             "background", "finance", "market", "analysis", "news",
             "research", "intelligence"]
    for n in sorted(names, key=order.index):
        mod = _module(n)
        engine.register_module(mod)
        instances[n] = mod
    if start:
        engine.start()
    return engine, instances


def service(engine: CoreEngine, name: str) -> Any:
    return engine.get_service(name)


def wait_until(predicate, *, timeout: float = 10.0,
               interval: float = 0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def sample_bars(symbol: str, n: int, *, start_price: float = 100.0,
                start_day: int = 1, interval_days: int = 1
                ) -> list[dict[str, Any]]:
    """Deterministic OHLCV series (no RNG): gentle uptrend + wobble."""
    from datetime import date, timedelta
    bars: list[dict[str, Any]] = []
    d0 = date(2025, 1, start_day)
    price = start_price
    for i in range(n):
        d = d0 + timedelta(days=i * interval_days)
        drift = 0.15 if i % 3 else -0.08
        o = price
        c = price + drift
        h = max(o, c) + 0.4
        lo = min(o, c) - 0.3
        bars.append({
            "symbol": symbol, "interval": "1d",
            "ts": f"{d.isoformat()}T00:00:00+00:00",
            "open": round(o, 4), "high": round(h, 4),
            "low": round(lo, 4), "close": round(c, 4),
            "volume": 1_000_000 + i * 25_000,
        })
        price = c
    return bars
