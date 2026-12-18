"""Group 8 — token accounting: estimation, usage tracking, per-model
and per-task statistics, actual vs estimated sources."""

from __future__ import annotations

import pytest

from omar_ai import Usage, UsageSource, estimate_messages, estimate_tokens
from omar_ai.tokens import UsageRecord, UsageTracker
from omar_ai.types import Message


class TestEstimation:
    def test_empty_string_is_zero(self):
        assert estimate_tokens("") == 0

    def test_estimate_scales_with_length(self):
        short = estimate_tokens("hello")
        long = estimate_tokens("hello " * 100)
        assert 0 < short < long

    def test_estimate_is_deterministic(self):
        text = "The quick brown fox jumps over the lazy dog"
        assert estimate_tokens(text) == estimate_tokens(text)

    def test_estimate_messages_counts_all(self):
        msgs = (
            Message.system("system part"),
            Message.user("user part"),
            Message.assistant("assistant part"),
        )
        n = estimate_messages(msgs)
        assert n >= sum(estimate_tokens(m.content) for m in msgs)


def record(
    correlation_id: str = "c1",
    *,
    provider: str = "p",
    model: str = "m",
    task: str = "general",
    input_tokens: int = 100,
    output_tokens: int = 50,
    source: UsageSource = UsageSource.ACTUAL,
    cost_usd: float | None = 0.001,
    latency_ms: float = 10.0,
) -> UsageRecord:
    return UsageRecord(
        correlation_id=correlation_id,
        provider=provider,
        model=model,
        task_type=task,
        namespace="default",
        usage=Usage(input_tokens, output_tokens, source=source),
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        cached=False,
        timestamp=1_000.0,
    )


class TestUsageTracker:
    def test_totals(self):
        t = UsageTracker()
        t.record(record("a"))
        t.record(record("b", input_tokens=200, output_tokens=100))
        totals = t.totals()
        assert totals["requests"] == 2
        assert totals["input_tokens"] == 300
        assert totals["output_tokens"] == 150
        assert totals["input_tokens"] + totals["output_tokens"] == 450

    def test_by_model_stats(self):
        t = UsageTracker()
        t.record(record("a", model="m1", input_tokens=10, output_tokens=5))
        t.record(record("b", model="m1", input_tokens=20, output_tokens=5))
        t.record(record("c", model="m2", input_tokens=7, output_tokens=3))
        by_model = t.by_model()
        assert set(by_model) == {"p/m1", "p/m2"}
        m1 = by_model["p/m1"]
        assert m1["requests"] == 2
        assert m1["input_tokens"] == 30
        assert m1["output_tokens"] == 10
        assert m1["cost_usd"] == pytest.approx(0.002)

    def test_by_task_stats(self):
        t = UsageTracker()
        t.record(record("a", task="reason", input_tokens=100))
        t.record(record("b", task="reason", input_tokens=200))
        t.record(record("c", task="classify", input_tokens=50))
        by_task = t.by_task()
        assert by_task["reason"]["requests"] == 2
        assert by_task["reason"]["input_tokens"] == 300
        assert by_task["classify"]["requests"] == 1

    def test_actual_vs_estimated_counted_separately(self):
        t = UsageTracker()
        t.record(record("a", source=UsageSource.ACTUAL,
                        input_tokens=60, output_tokens=40))
        t.record(record("b", source=UsageSource.ESTIMATED,
                        input_tokens=60, output_tokens=40))
        totals = t.totals()
        assert totals["actual_usage_requests"] == 1
        assert totals["actual_usage_tokens"] == 100
        assert totals["estimated_usage_tokens"] == 100

    def test_estimated_never_claimed_as_actual(self):
        t = UsageTracker()
        t.record(record("a", source=UsageSource.ESTIMATED,
                        input_tokens=50, output_tokens=50))
        totals = t.totals()
        # estimated usage is not added to the billing-grade bucket
        assert totals["actual_usage_tokens"] == 0
        assert totals["estimated_usage_tokens"] == 100

    def test_record_limit_bounds_memory(self):
        t = UsageTracker(max_records=10)
        for i in range(50):
            t.record(record(f"c{i}"))
        assert len(t.recent(100)) == 10

    def test_recent_and_clear(self):
        t = UsageTracker()
        t.record(record("a"))
        assert len(t.recent()) == 1
        t.clear()
        assert t.totals()["requests"] == 0

    def test_latency_tracked_per_model(self):
        t = UsageTracker()
        t.record(record("a", model="fast", latency_ms=5.0))
        t.record(record("b", model="fast", latency_ms=15.0))
        m = t.by_model()["p/fast"]
        assert m["avg_latency_ms"] == pytest.approx(10.0)


class TestUsageType:
    def test_total_tokens(self):
        u = Usage(input_tokens=10, output_tokens=5)
        assert u.total_tokens == 15

    def test_is_actual_flag(self):
        assert Usage(1, 1, source=UsageSource.ACTUAL).is_actual is True
        assert Usage(1, 1, source=UsageSource.ESTIMATED).is_actual is False

    def test_usage_addition(self):
        a = Usage(10, 5)
        b = Usage(3, 2)
        c = a + b
        assert c.input_tokens == 13
        assert c.output_tokens == 7


class TestAccountingThroughService:
    def test_service_records_usage_per_model_and_task(self):
        from omar_ai import ChatRequest, TaskType
        from tests.ai_utils import inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            inf.complete(ChatRequest.of("a", task_type=TaskType.REASON))
            inf.complete(ChatRequest.of("b", task_type=TaskType.CLASSIFY))
            usage = inf.status()["usage"]
            assert usage["requests"] == 2
            by_model = inf.usage.by_model()
            assert any(k.startswith("mock/") for k in by_model)
            by_task = inf.usage.by_task()
            assert "reason" in by_task
            assert "classify" in by_task
        finally:
            engine.stop()

    def test_estimated_usage_warning_on_result(self):
        from tests.ai_utils import general, inference, make_engine

        engine = make_engine()
        try:
            inf = inference(engine)
            result = inf.complete(general())
            assert any("estimated" in w for w in result.warnings)
            assert result.usage.source is UsageSource.ESTIMATED
        finally:
            engine.stop()
