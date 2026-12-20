"""Shared harness for offline Phase 2 examples.

Self-contained (no tests/ imports): builds a real engine over a
temporary SQLite database with the mock provider where AI is used.
Every example runs with ZERO network access.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

AI_CFG: dict[str, Any] = {
    "providers": [{"id": "mock", "kind": "mock",
                   "models": ["mock-economy", "mock-standard",
                              "mock-premium"]}],
    "model_tiers": {"mock-economy": "economy",
                    "mock-standard": "standard",
                    "mock-premium": "premium"},
    "retry": {"max_attempts": 3, "base_delay": 0.0, "max_delay": 0.0,
              "jitter": 0.0},
}

_MODULE_IDS = {
    "data": "data.infrastructure",
    "evidence": "evidence.truth",
    "memory": "memory.knowledge",
    "acquire": "data.acquisition",
    "ai": "ai.intelligence",
    "background": "background",
    "finance": "finance.core",
    "market": "market.data",
    "analysis": "analysis.engine",
    "news": "news.intelligence",
    "research": "research.engine",
    "intelligence": "intelligence.research",
}

_ORDER = ["data", "evidence", "memory", "acquire", "ai", "background",
          "finance", "market", "analysis", "news", "research",
          "intelligence"]


def _module(name: str):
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


class ExampleStack:
    """Context-manager engine builder for examples."""

    def __init__(self, *names: str) -> None:
        self.names = names
        self._tmp: Path | None = None
        self.engine: Any = None

    def __enter__(self) -> Any:
        from omar_core import CoreEngine
        # memory requires evidence — expand transparently
        names = list(self.names)
        if "memory" in names and "evidence" not in names:
            names.append("evidence")
            self.names = tuple(names)
        self._tmp = Path(tempfile.mkdtemp(prefix="phase2_example_"))
        cfg: dict[str, Any] = {"modules": {}}
        cfg["modules"]["data.infrastructure"] = {
            "database": {"path": str(self._tmp / "example.sqlite3")},
            "storage": {"root": str(self._tmp / "storage")},
            "backup": {"dir": str(self._tmp / "backups")},
        }
        for n in names:
            if n in ("data", "evidence", "memory", "acquire"):
                if n == "evidence" or n == "memory":
                    cfg["modules"].setdefault("evidence.truth", {})
                continue
            if n == "ai":
                cfg["modules"]["ai.intelligence"] = dict(AI_CFG)
                continue
            if n == "background":
                cfg["modules"]["background"] = {
                    "tick_interval_seconds": 0.01,
                    "outbox_poll_seconds": 0.05,
                    "scheduler_tick_seconds": 0.05,
                    "outbox_batch_size": 50,
                }
                continue
            cfg["modules"][_MODULE_IDS[n]] = {}
        self.engine = CoreEngine(cfg)
        for n in sorted(self.names, key=_ORDER.index):
            self.engine.register_module(_module(n))
        self.engine.start()
        return self.engine

    def __exit__(self, *exc: Any) -> None:
        if self.engine is not None:
            self.engine.stop()
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)


def bars(symbol: str, n: int, start_price: float = 100.0
         ) -> list[dict[str, Any]]:
    """Deterministic OHLCV series (no RNG)."""
    from datetime import date, timedelta
    out: list[dict[str, Any]] = []
    d0 = date(2025, 1, 1)
    price = start_price
    for i in range(n):
        d = d0 + timedelta(days=i)
        drift = 0.6 if i % 3 else -0.35
        o = price
        c = price + drift
        out.append({
            "symbol": symbol, "interval": "1d",
            "ts": f"{d.isoformat()}T00:00:00+00:00",
            "open": round(o, 4), "high": round(max(o, c) + 0.5, 4),
            "low": round(min(o, c) - 0.4, 4), "close": round(c, 4),
            "volume": 1_000_000 + i * 25_000,
        })
        price = c
    return out


def banner(title: str) -> None:
    print(f"\n=== {title} ===")
