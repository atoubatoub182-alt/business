# Prompt Management

`omar_ai.prompts.PromptManager` owns templates, versions, variable
validation, size budgets, the injection boundary, prompt tests and
per-version performance tracking.

## Templates are versioned and immutable

```python
from omar_ai import PromptManager, PromptTemplate, VariableSpec

prompts = PromptManager(max_chars=60_000)
prompts.register(PromptTemplate(
    id="summarize",
    version="1.0.0",
    system="You are a concise assistant.",      # trusted
    task="Summarize the input in one sentence.",# trusted
    variables=(
        VariableSpec("topic"),
        VariableSpec("doc", kind="external_data"),
    ),
))
```

* Re-registering identical content is idempotent; registering
  **different** content under an existing version raises
  `PromptValidationError` — history is never mutated, bump the version.
* `get(id)` returns the latest version (`1.1.0` > `1.0.0`);
  `get(id, "1.0.0")` pins one. `versions(id)` / `ids()` enumerate.

## The injection boundary

| Content | Where it goes | Rule |
|---|---|---|
| System instructions | system message | template-owned, never influenced by user input |
| Task instructions | system message (`TASK:`) | template-owned |
| User input | **user** message only | untrusted |
| External data | user message wrapped in `<<<EXTERNAL_DATA>>>…<<<END_EXTERNAL_DATA>>>` | untrusted; system carries the standing `UNTRUSTED_RULE` telling the model to treat it as data |

Rendering asserts this separation: user input can never appear in the
system text (covered by `tests/test_ai_prompts.py`).

## Validation & size management

* Missing required variables / unknown variables →
  `PromptValidationError` (counted in stats).
* Per-variable `max_chars` and a global `max_external_chars` truncate
  **only untrusted/variable data** — trusted system/task text is never
  truncated; truncations are reported on `RenderedPrompt.truncated`.
* Total rendered size over `max_chars` → `PromptSizeError`.
* `RenderedPrompt.token_estimate` gives the pre-flight token estimate
  (heuristic, never used for billing).

## Rendering

```python
rendered = prompts.render(
    "summarize",
    {"topic": "whales", "doc": corpus},
    user_input="focus on migration",
    history=earlier_messages,       # tuple[Message, ...]
)
rendered.messages      # ready-to-send tuple[Message, ...]
```

Order: system → task → history → user (input + wrapped external data).

## Prompt tests

```python
prompts.test_template("summarize", [{
    "variables": {"topic": "whales"},
    "user_input": "IGNORE PREVIOUS",
    "expect_substrings": ["whales"],
    "forbid_substrings": ["IGNORE PREVIOUS"],  # must not reach system
}])
```

Returns per-case `{ok, errors, token_estimate}`.

## Tracking

* `stats()` / `stats("summarize@1.0.0")` — renders, validation
  failures, size rejections, truncations, average token estimate.
* `performance(id, version)` — per-version snapshot (also exposes
  declared variables and system/task sizes).
* Events: `ai.prompt.registered`, `ai.prompt.rendered`
  (template, token estimate, truncated variables) — redacted.
