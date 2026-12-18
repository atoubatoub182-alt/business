# AI Examples

Runnable patterns — every snippet mirrors tested code
(`tests/test_ai_*.py`).

## 1. Basic completion through the module

```python
from omar_core import CoreEngine
from omar_ai import AIIntelligenceModule, ChatRequest, TaskType, Complexity

engine = CoreEngine({"modules": {"ai.intelligence": {
    "providers": [{"id": "mock", "kind": "mock",
                   "models": ["mock-economy", "mock-standard", "mock-premium"]}],
    "model_tiers": {"mock-economy": "economy",
                    "mock-standard": "standard",
                    "mock-premium": "premium"},
}}})
engine.register_module(AIIntelligenceModule())
engine.start()

inf = engine.get_service("ai.inference")
result = inf.complete(ChatRequest.of(
    "Summarize quarterly risk",
    task_type=TaskType.SUMMARIZE,
    complexity=Complexity.MEDIUM,
))
print(result.model, result.cost.usd, result.warnings)
engine.stop()
```

## 2. Configure GPT-6 Astra (needs `OPENAI_API_KEY`)

```python
engine = CoreEngine({"modules": {"ai.intelligence": {
    "providers": [{"id": "astra", "kind": "astra"}],   # api: responses
    "budget": {"global_limit_usd": 600.0, "daily_limit_usd": 20.0},
    "routing": {"allow_fallback": True},
}}})
# provider.available() is (False, "OPENAI_API_KEY not set") until the
# env var exists — routing then skips it; no key is ever stored.
```

## 3. Streaming

```python
handle = inf.stream(ChatRequest.of("Tell me a story"))
for chunk in handle:
    print(chunk.delta, end="", flush=True)
print()
print("final:", handle.result.text if handle.result else None)
```

Mid-stream failures raise after the partial deltas; nothing is
cached (Reliability doc).

## 4. Structured output with schema + repair

```python
schema = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "confidence": {"type": "number"},
        "uncertainty": {"type": "string"},
    },
    "required": ["answer", "confidence"],
    "additionalProperties": False,
}
result, typed = inf.structured(ChatRequest.of("2+2?"), schema)
if typed.valid:
    print(typed.data, typed.confidence, typed.uncertainty)
else:
    print("schema errors:", typed.schema_errors)
```

## 5. Conversations with isolation & budgets

```python
from omar_ai import ContextManager, Message

ctx = engine.get_service("ai.context")
ns = ContextManager.make_namespace("alice")
ctx.create(ns, "c1")
ctx.add_message(ns, "c1", Message.user("What is a limit order?"))
ctx.add_message(ns, "c1", Message.assistant("A buy/sell at a price…"))

messages, sel = ctx.build_messages(
    namespace=ns, conversation_id="c1",
    system_text="You are a trading assistant.",
    user_input="And a stop order?",
    budget_tokens=4_000,
)
print(sel.as_dict())   # tokens kept/dropped/filtered
```

## 6. Prompt templates

```python
from omar_ai import PromptManager, PromptTemplate, VariableSpec

prompts = engine.get_service("ai.prompts")
prompts.register(PromptTemplate(
    id="extract", version="1.0.0",
    system="Extract the requested fields as JSON.",
    variables=(VariableSpec("fields"),),
))
rendered = prompts.render("extract", {"fields": "name, date"})
inf.complete(ChatRequest.of(
    rendered.messages[-1].content,
    messages=rendered.messages,
))
```

## 7. Budget control

```python
budget = engine.get_service("ai.budget)
print(budget.snapshot()["total_spend_usd"],
      budget.snapshot()["provider_balance_known"])   # False, always
budget.emergency_stop("unusual activity")
# → inf.complete(...) raises BudgetStoppedError until:
budget.reset(reason="reviewed")
```

## 8. Fallback with visible degradation

```python
# primary fails → served by backup; result.route.used_fallback is True,
# result.route.degraded flags a quality/cost class change, warnings say:
# 'served by fallback backup/mock-economy: quality or cost class changed'
result = inf.complete(ChatRequest.of("hello"))
assert any("fallback" in w for w in result.warnings)
```

## 9. Cancellation

```python
from omar_ai import CancellationToken

token = CancellationToken()
# another thread: token.cancel()
inf.complete(ChatRequest.of("long job", cancel_token=token))
# → RequestCancelledError, ai.request.cancelled event, no retry
```

## 10. Multi-model cross-validation

```python
from omar_ai import ModelRole

orch = engine.get_service("ai.orchestration")
orch.assign(ModelRole.VALIDATION, "mock", "mock-premium")
outcome = orch.cross_validate(
    run_id="run-1",
    producer_result=result,
    claim="revenue grew 12% QoQ",
)
print(outcome.as_dict())   # checked/agree/notes — None means unverified
```

## 11. Observability

```python
monitor = engine.get_service("ai.monitor")
print(monitor.snapshot()["latency_ms"])      # p50/p95/max
print(monitor.snapshot()["cache"])
for log in monitor.recent_logs(10):          # redacted
    print(log["correlation_id"], log["model"], log["cost_usd"])
```
