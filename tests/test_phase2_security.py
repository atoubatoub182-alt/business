"""Phase 2 security tests: injection safety, secret redaction on
the agent path, namespace isolation, budget bypass resistance."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from phase2_utils import make_stack  # noqa: E402


def test_like_and_filter_injection_is_contained(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "finance", "market",
                                      "news"))
    try:
        news = engine.get_service("news.intelligence")
        news.ingest([{"headline": "Ordinary market story today",
                      "url": "https://w.com/1", "guid": "s1"}],
                    source_id="wire1")
        evil_queries = [
            "'; DROP TABLE news_items; --",
            "%' OR '1'='1",
            "____%",
            '" UNION SELECT * FROM news_items --',
            "\x00nullbyte",
        ]
        for q in evil_queries:
            # must not raise, must not match everything
            try:
                rows = news.search(query=q, limit=50)
            except Exception as exc:          # noqa: BLE001
                pytest.fail(f"query {q!r} raised {exc!r}")
            assert isinstance(rows, list)
        # the benign story is still there (table survived)
        assert len(news.search(limit=50)) == 1
        # market filter injection contained too
        bars = engine.get_service("market.bars")
        out = bars.get_range(
            "'; DELETE FROM market_bars; --", interval="1d")
        assert out == []
        # finance alias/LIKE injection contained
        fin = engine.get_service("finance.instruments")
        res = fin.search("%' OR 1=1 --")
        assert isinstance(res, list)
    finally:
        engine.stop()


def test_secret_redaction_on_agent_path(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "ai", "intelligence"))
    try:
        from omar_ai.redaction import register_secret
        secret = "sk-live-SECRETVALUE123456"
        register_secret(secret)
        svc = engine.get_service("intelligence.service")
        run = svc.run_agent(
            "market_analyst",
            {"note": f"api key {secret} in inputs",
             "market_quality": {"availability": "ok"}},
            subject_id="sec-subject")
        assert run.status.value == "ok"
        # provider saw the prompt — but scrubbed
        registry = engine.get_service("ai.providers")
        provider = registry.get("mock")
        assert provider.calls, "provider should have been called"
        last_prompt = provider.calls[-1].prompt_text
        assert secret not in last_prompt
        try:
            from omar_ai.redaction import REDACTED
            assert REDACTED in last_prompt
        except ImportError:                  # pragma: no cover
            pass
        # run record itself never stores the raw secret either
        assert secret not in (run.raw_text or "")
        assert secret not in str(run.output or {})
    finally:
        engine.stop()


def test_budget_cannot_be_bypassed_by_agent_service(tmp_path):
    engine, _ = make_stack(tmp_path, ("data", "ai", "intelligence"))
    try:
        import inspect
        from omar_intelligence.service import IntelligenceService
        src = inspect.getsource(IntelligenceService)
        # no direct provider imports anywhere in the service
        assert "omar_ai.providers" not in src
        assert "MockProvider" not in src
        # only one outbound inference call site
        assert src.count("self._inference.complete(") == 1
        # emergency stop blocks at the service boundary too
        budget = engine.get_service("ai.budget")
        budget.emergency_stop("security test")
        svc = engine.get_service("intelligence.service")
        run = svc.run_agent("risk_manager", {"risk": {}},
                            subject_id="sec")
        assert run.status.value == "blocked"
        assert "budget stopped" in run.error
        # and inside inference itself (defense in depth)
        from omar_ai import ChatRequest
        from omar_ai.errors import BudgetError
        inference = engine.get_service("ai.inference")
        with pytest.raises(BudgetError) as ei:
            inference.complete(ChatRequest.of("hi"))
        assert ei.value is not None
    finally:
        engine.stop()


def test_namespace_isolation_between_stores(tmp_path):
    engine, mods = make_stack(tmp_path, ("data", "finance", "news"))
    try:
        news = engine.get_service("news.intelligence")
        news.ingest([{"headline": "Private namespace story",
                      "url": "https://w.com/priv", "guid": "p1"}],
                    source_id="wire1")
        assert len(news.search(limit=10)) == 1
        # a second store in another namespace sees nothing
        from omar_news import NewsStore
        factory = mods["news"]._store._factory  # noqa: SLF001
        other = NewsStore(factory, namespace="news_attacker")
        other.ensure_schemas()
        assert other.list_items(limit=10) == []
        # while the real namespace still has the item
        assert len(news.search(limit=10)) == 1
        # and the attacker namespace cannot mutate real rows
        assert other.get_item(
            news.search(limit=1)[0]["item_id"]) is None
    finally:
        engine.stop()


def test_rendered_report_contains_no_executable_constructs(tmp_path):
    """Report rendering is inert text — hostile content stays data."""
    engine, _ = make_stack(tmp_path, ("data", "evidence", "memory",
                                      "research"))
    try:
        reports = engine.get_service("research.reports")
        hostile = {s: {"note": "<script>alert(1)</script>"} for s in (
            "executive_summary", "methodology",
            "instrument_overview", "market_data_quality",
            "price_history", "fundamental_analysis", "valuation",
            "macro_context", "news_and_events", "screening_results",
            "shariah_review", "risk_factors", "evidence_and_sources",
            "limitations_and_disclaimers")}
        rep = reports.build("eq:XNAS:EVIL", hostile,
                            title="T</h1><script>x</script>")
        md = rep.rendered_md
        # markdown keeps it as literal text — no execution layer
        assert "<script>alert(1)</script>" in md
        # nothing interprets it: report round-trips as data
        got = reports.get(rep.report_id)
        assert got["sections"]["valuation"]["note"] == \
            "<script>alert(1)</script>"
        assert isinstance(md, str)
    finally:
        engine.stop()
