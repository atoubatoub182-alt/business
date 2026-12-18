# AI Testing

Phase 1.2 ships **353 new tests in 17 groups**; the full suite is
**788 tests** (435 Phase 1.1 + 353 AI), all green, all offline.

```bash
python3 -m pytest tests/ -q                 # full suite (788)
python3 -m pytest tests/ -q -k ai           # AI groups only
python3 -m pytest tests/test_ai_astra.py -q # one group
```

## The 17 groups

| # | File | Covers |
|---|---|---|
| 1 | `test_ai_providers.py` | provider interface, registry, factories, capability discovery, health, module service wiring |
| 2 | `test_ai_astra.py` | GPT-6 adapter via fake transport: spec facts, endpoints, auth, params, usage shapes, SSE, errors, health probe, lifecycle |
| 3 | `test_ai_router.py` | adequacy scoring, policy, assignments, capability filtering, explicit models, fallback chains |
| 4 | `test_ai_fallback.py` | failover, degraded flags, events, exhaustion, budget stop before I/O |
| 5 | `test_ai_prompts.py` | registration/versioning, validation, size caps, injection boundary, prompt tests, tracking |
| 6 | `test_ai_context.py` | isolation, budgets, relevance, compression, TTL/per-message expiry, message assembly |
| 7 | `test_ai_structured.py` | JSON-Schema subset, extraction, parsing, single repair, confidence/uncertainty envelope |
| 8 | `test_ai_tokens.py` | estimators, per-model/per-task stats, actual vs estimated accounting |
| 9 | `test_ai_budget.py` | $600 ceiling, daily/request/per-request limits, alerts, stop/reset, forecast honesty |
| 10 | `test_ai_retry.py` | backoff, jitter, Retry-After, rate limiter, cancellation, timeouts |
| 11 | `test_ai_breaker.py` | breaker state machine, probes, per-provider isolation, health visibility |
| 12 | `test_ai_cache.py` | key material, TTL/LRU, namespace isolation, policies, service-level hits |
| 13 | `test_ai_failures.py` | dedup (incl. threads), partial streams, outages, recovery, repair budgeting |
| 14 | `test_ai_security.py` | redaction, no keys in code, env-only credentials, event/log scrubbing |
| 15 | `test_ai_integration.py` | module lifecycle, services, events, health, restart, multi-engine, DI, core guard |
| 16 | `test_ai_regression.py` | Phase 1.1 surface guard + performance/concurrency bounds |
| 17 | `test_ai_orchestration.py` | roles, step/token/loop guards, cross-model validation |

## Principles

* **No internet.** Mock providers and `FakeTransport` script every
  response; test success never depends on the network. Real-API tests
  run only when credentials are present *and* permitted — none exist
  in this environment, so the Astra live path is marked
  *unverified* (architecture readiness ≠ live connection).
* **No weakened Phase 1.1 tests.** The original 435 run unchanged.
* **Plain pytest** — no plugins; runtime stays stdlib-only.
* **Deterministic failures** — scripted `fail_times`, fake clocks,
  zero-delay retries/jitter where timing would flake.

## Writing a new provider test

```python
from tests.ai_utils import FakeTransport, FakeResponse, json_body

transport = FakeTransport([FakeResponse(200, body=json_body({...}))])
provider = AstraProvider(transport=transport, api_key="sk-test-…")
assert provider.complete(req).text == "…"
```

`FakeTransport` honours the transport contract (typed
timeout/connection errors, lower-cased headers, line-by-line SSE), so
tests exercise exactly what production code sees.
