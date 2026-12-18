# Security

Threat focus: credential leakage, cross-tenant data mixing, prompt
injection, and unbounded spend.

## Credentials

* **Environment only.** The Astra adapter reads `OPENAI_API_KEY`
  (configurable via `api_key_env`). No key is accepted from config
  values, code, or repository files; `api_key=` exists solely for
  tests and is documented as such.
* **No keys in Git.** `tests/test_ai_security.py` scans every file
  under `omar_ai/` for key-shaped literals (`sk-…`, `AKIA…`) — the
  suite fails if one appears.
* Metadata, snapshots and events never contain key material
  (asserted in tests).

## Redaction (`omar_ai.redaction`)

Two layers, both applied to every payload that leaves the layer:

1. **Key-based** (inherits `omar_core.redaction`): any mapping key
   matching `pass|secret|token|api_key|auth|…` → `***REDACTED***`.
2. **Value-based scrubbing** for free text:
   `Bearer/Basic/token …`, `sk-…` / `sk-proj-…`, ≥32-hex runs,
   `AKIA…`, JWTs, plus exact values registered via
   `register_secret()` (e.g. the loaded API key).

Applied to: EventBus payloads (`safe_event_payload`), monitor
snapshots, recent logs, provider status, route records. With
`log_content: false` (default) prompt/response text is **never**
stored — only sizes and a sha256 content hash; enabling it stores
truncated, scrubbed snippets only.

## Context isolation

* Namespace-per-user (`user:<id>`), cross-namespace access raises
  `ContextIsolationError`, same-id conversations still separate.
* Cache keys embed the namespace **and** entries store their
  namespace, re-checked on read — a misderived key cannot read
  another tenant's entry.
* `:sensitive` namespaces are never cached at all.

## Prompt-injection boundaries

See Prompt Management: system/task text is template-owned; user input
and external data live only in user messages, external data wrapped in
`<<<EXTERNAL_DATA>>>` markers with a standing untrusted-data rule in the
system prompt. Tests prove user input never reaches system text and
that prompt tests can assert `forbid_substrings`.

## Spend safety

Budget deny-first (Cost Controls): emergency stop, $600 global cap,
daily/request limits, per-request cap — all typed and tested;
repairs and fallbacks go through the same checks. No code path can
raise limits; `reset()` only clears a stop, never the limits.

## Safe cancellation & bounded resources

Cancellation is cooperative and non-destructive; logs/dedup/cache are
size-capped; retries, pipeline steps and token budgets are bounded —
no unbounded queues or memory growth under failure storms (see
`test_memory_stable_over_many_requests`).
