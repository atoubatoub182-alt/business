# Provider Integration

The provider layer is a classic adapter architecture: one abstract
interface, a registry with factories, capability discovery, health
reporting, and per-provider lifecycle.

## The interface (`omar_ai.providers.base.AIProvider`)

Every provider implements:

```python
class AIProvider(ABC):
    @property
    def metadata(self) -> ProviderMetadata: ...      # static facts
    def available(self) -> tuple[bool, str]: ...      # cheap, NO I/O
    def check_health(self) -> ProviderHealth: ...     # optional probe
    def complete(self, request: ChatRequest) -> ProviderResponse: ...
    def stream(self, request: ChatRequest) -> Iterator[StreamChunk]: ...
    def close(self) -> None: ...                      # idempotent
```

Helpers: `supports(capability)`, `default_price_card(model)`,
`record_latency(ms)`.

### `ProviderMetadata` (version/compat/verification)

```python
ProviderMetadata(
    id="astra", name="GPT-6 Astra (OpenAI)",
    adapter_version="1.0.0",          # adapter implementation version
    protocol="openai-responses-v1",   # wire protocol family
    models=(ModelInfo(...),),         # id, context window, caps, prices
    capabilities=(ProviderCapability.CHAT, ...),
    verification="verified-docs",     # how integration facts were checked
    verification_sources=(...), notes="...",
)
```

`verification` is a **required honesty field**: it records how the
adapter's facts were established. The Astra adapter's `notes` states
plainly that the live connection was not verified in this environment.

`ModelInfo` carries `context_window`, `max_output_tokens`,
`capabilities` (CHAT, STREAMING, JSON_SCHEMA, JSON_OBJECT,
REASONING_EFFORT), reasoning efforts, and price cards
(`input_per_mtok`, `output_per_mtok`, `cached_input_per_mtok`).

## Registry (`omar_ai.providers.registry.ProviderRegistry`)

* `register(provider)` / `replace(provider)` / `remove(id)` /
  `get(id)` / `ids()` / `all()`
* `register_factory(kind, fn)` + `create(kind, cfg)` — configuration
  instantiates providers; unknown kinds / bad config raise
  `AIConfigurationError`, never silently fall back.
* `capability_matrix()` → `{provider: {model: [capabilities]}}` with
  **zero I/O**; `models_with_capability(cap)` → `[(provider, model)]`;
  `find_model(id)` → hosting provider.
* `health()` → per-provider `ProviderHealth` (status/reason/latency);
  `available_providers()`; `metadata_snapshot()`.
* `close()` — releases every provider (called by the module's
  `shutdown()`), swallowing per-provider errors so shutdown completes.

`build_default_registry()` wires factories for the two built-in kinds:
`mock` and `astra`. **Nothing is instantiated until configured** —
there is no default provider, so mock output can never be mistaken
for a real model in production.

## Configuration

```json
{"modules": {"ai.intelligence": {"providers": [
  {"id": "astra", "kind": "astra", "model": "gpt-6-astra", "api": "responses"},
  {"id": "offline", "kind": "mock", "models": ["mock-standard"]}
]}}}
```

* `id` maps to the provider id; `kind` selects the factory.
* Mock accepts `models` (names from `mock-economy/standard/premium`),
  `scripted`, `handler`, `fail_times`, `fail_with`, `delay_seconds`,
  `stream_chunks`, `unavailable_reason`.
* Astra accepts `model`, `api` (`responses`|`chat`), `base_url`,
  `api_key_env`, `timeout_seconds`, `extra_headers`.
* `model_tiers` (module config) annotates models with quality tiers
  (`economy|standard|premium`) for the router.

## Availability vs. health

* `available()` — **no network**: credentials + config sanity. Used by
  routing on every request.
* `check_health()` — explicit probe (Astra: `GET /v1/models/{model}`).
  Never runs implicitly; results feed diagnostics.
* A provider that is unavailable is skipped by routing entirely and
  its `calls` stay empty — it is never invoked and never advertised.

## Adding a provider

1. Subclass `AIProvider`, fill `metadata` (with `verification`).
2. Raise only typed errors from `omar_ai.errors`
   (`ProviderServerError`, `ProviderTimeoutError`, …) — the transport
   contract maps socket failures to `ProviderTimeoutError` /
   `TransportError` so the retry policy can classify them.
3. `registry.register_factory("kind", factory)` (or register the
   instance directly).
4. No core changes required.
