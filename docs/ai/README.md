# AI Intelligence Core — Documentation (Phase 1.2)

Guides for the `omar_ai` package. All documents match the shipped
code; examples are drawn from the test suite.

| Doc | Topic |
|---|---|
| [ai-architecture.md](ai-architecture.md) | layering, request flow, module integration, service ids |
| [provider-integration.md](provider-integration.md) | AIProvider interface, registry, capabilities, health, config |
| [gpt-6-astra.md](gpt-6-astra.md) | verified GPT-6 Astra spec, configuration, honesty notes |
| [model-routing.md](model-routing.md) | scoring, policy, assignments, fallback & degradation |
| [prompt-management.md](prompt-management.md) | templates, versions, injection boundary, tests, tracking |
| [context-management.md](context-management.md) | isolation, budgets, relevance, compression, expiry |
| [cost-controls.md](cost-controls.md) | $600 budget, limits, alerts, stop, forecast honesty |
| [reliability.md](reliability.md) | timeouts, retry, breaker, fallback, dedup, cancellation |
| [security.md](security.md) | credentials, redaction, isolation, injection, spend safety |
| [testing.md](testing.md) | the 17 test groups, offline principles, how to run |
| [examples.md](examples.md) | 11 runnable patterns |

Phase 1.1 core documentation lives in [`../README.md`](../README.md).
