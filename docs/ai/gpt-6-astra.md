# GPT-6 Astra Configuration

Adapter: `omar_ai.providers.astra.AstraProvider`.

> **Honesty note.** Every request/response fact below was verified
> against published documentation (sources in `verification_sources`
> of the provider metadata; verification date 2026-12-18). A **live
> connection was NOT established** in this environment: no API
> credentials are available and egress is restricted. The adapter is
> tested end-to-end through an injected transport (see
> `tests/test_ai_astra.py`), not against the real endpoint.

## Verified specification

| Item | Value |
|---|---|
| API model id | `gpt-6-astra` (lowercase, hyphenated — the UI name is not the API id) |
| Base URL | `https://api.openai.com/v1` |
| Auth | `Authorization: Bearer $OPENAI_API_KEY` (env var `OPENAI_API_KEY`) |
| Endpoints | `/v1/responses` (recommended), `/v1/chat/completions`, `/v1/batch` |
| Not supported | Realtime, Assistants, Fine-tuning, Embeddings, moderation, legacy Completions (`/v1/messages` → HTTP 400) |
| Context window | 1,050,000 tokens (≈922,000 prompt) |
| Max output | 128,000 tokens |
| Streaming | SSE (`stream: true`) |
| Structured output | JSON-schema format on both APIs (`text.format` / `response_format`) |
| Reasoning effort | `low` · `medium` · `high` · `xhigh` · `max` (`none` → HTTP 400) |
| Removed params | `temperature`, `top_p`, `top_logprobs`, `logprobs` — rejected **client-side** |
| Pricing (2026-09-16) | $10.00 / MTok input · $50.00 / MTok output · $1.00 / MTok cached input |
| Model check | `GET /v1/models/gpt-6-astra` |
| Tiers | Build / Launch / Grow rate limits — no free tier |

Unverifiable-from-here items (documented, not invented): exact
account-specific rate limits, billing/credit state, and organization
policy gates (zero-data-retention approval).

## Configuration

```json
{"modules": {"ai.intelligence": {"providers": [
  {"id": "astra", "kind": "astra"}
]}}}
```

Optional keys: `model` (default `gpt-6-astra`), `api` (`responses`
default, or `chat`), `base_url`, `api_key_env`, `timeout_seconds`
(default 60), `extra_headers`.

The provider is **unavailable until `OPENAI_API_KEY` exists** in the
environment — `available()` returns `(False, "OPENAI_API_KEY not set")`
without any network call. Keys are read from the environment only;
they never appear in code, config, metadata, logs or events.

## Request building

* Responses API: `{"model", "input": [{role, content}...], "stream",
  "max_output_tokens"?, "reasoning": {"effort": ...}?,
  "text": {"format": {"type": "json_schema", ...}}?}`
* Chat API: `messages` + `max_completion_tokens` +
  `reasoning_effort` + `response_format` (+ `stream_options`
  for usage on streams).
* `X-Correlation-ID` header carries the request correlation id.
* Forbidden parameters raise `ProviderProtocolError` **before** any
  bytes leave the process.

## Responses

* Text is extracted from `output_text` or the canonical
  `output[] → content[] → output_text` items (reasoning items skipped).
* Usage: Responses shape (`input_tokens`/`output_tokens`) or Chat
  shape (`prompt_tokens`/`completion_tokens`) — both recorded as
  `UsageSource.ACTUAL`.
* Errors: 401/403 → `ProviderAuthenticationError`, 429 →
  `ProviderRateLimitError` (+ `retry_after` from `Retry-After`),
  400/422 → `ProviderProtocolError`, 5xx → `ProviderServerError`,
  socket timeout → `ProviderTimeoutError`, connection failure →
  `TransportError`.
* Streaming: SSE events `response.output_text.delta` and
  `response.completed` (chat chunk shapes also handled); a transport
  `__ERROR__<status>__<body>` marker raises the typed error.

## Health & lifecycle

* `check_health()` → `GET {base}/v1/models/{model}` with a 15 s
  timeout; 200 → OK, 401/403 → FAILED, 5xx → DEGRADED.
* `close()` closes the transport (idempotent); connection reuse keeps
  a keep-alive pool per host inside `UrllibTransport`.

## Testing offline

```python
from omar_ai import AstraProvider
from tests.ai_utils import FakeTransport, FakeResponse, json_body

transport = FakeTransport([FakeResponse(200, body=json_body({...}))])
provider = AstraProvider(transport=transport, api_key="sk-test-…")
```
