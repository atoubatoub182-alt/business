# Cache Integration

**One cache implementation exists in this platform:
`omar_ai.cache.ResponseCache`.** `omar_data.cache.DataCache` is a
*unified interface* over it — not a second cache.

## How linking works

```python
cache = engine.get_service("data.cache")
cache.put("key", {"n": 1}, namespace="finance")
cache.get("key", namespace="finance")     # → {"n": 1}
cache.invalidate("key", namespace="finance")
cache.snapshot()                          # size/hits/misses/evictions…
cache.storage_key("finance", "key")       # composite key (see below)
```

At module init the data module resolves the optional `ai.cache`
service:

- **AI module present** → `AiCacheBackend(ai_response_cache)` — the
  *same instance* Phase 1.2 uses. A write through `data.cache` is
  readable through `ai.cache` (and vice versa) — proven in
  `tests/test_data_integration.py`.
- **AI module absent** → `MemoryCacheBackend()` which wraps
  `ResponseCache` — the *same class*, so behavior is identical.

`RedisCacheBackend` exists as a declared interface and its
constructor **raises `BackendUnavailableError`** — no Redis server,
client library or subscription exists here; it never pretends.

## Namespace isolation (the important part)

`ResponseCache` isolates by the `namespace=` argument it stores per
entry. To make composite isolation airtight (two namespaces reusing
the same raw key), `DataCache` composes the storage key:

```python
storage_key(ns, key) = sha256(ns + "\x00" + key)
```

- `get/put/invalidate` always pass the composed key **and**
  the namespace — an entry written in `finance` is invisible from
  `ops` even if both use raw key `"k"`;
- sensitive namespaces bypass caching entirely (policy prefixes +
  `:sensitive` suffix handled inside `ResponseCache` — data-layer
  namespace grammar keeps raw colons out of `DataCache`).

## Stampede prevention

`get_or_load(key, loader, *, namespace, ttl_seconds)`:

- single-flight: concurrent callers on a cold key coordinate through
  a condition variable; the loader runs **once** (test: 8 threads,
  barrier-synced, exactly 1 loader call);
- waiters re-read the cache after waiting (bounded retry) — no
  timers, no detached threads;
- loader exceptions propagate to every waiter without caching the
  failure.

## TTL, eviction, invalidation

- TTL per entry (`ttl_seconds`, default from policy);
- LRU eviction at `max_entries` (default **512** for the default
  policy — the perf suite asserts the cap holds under 5 000 writes);
- `invalidate(key, namespace=...)` removes one entry (composed key
  under the hood); `clear()` empties the namespace's view.

## Never-cache policy

Not cached (by design):

1. sensitive namespaces (`sensitive_prefixes` + `:sensitive` in
   `ResponseCache` policy);
2. values rejected by `max_entry_bytes`;
3. disabled policy (`enabled=False`) — `get` always misses;
4. failures — exceptions from `get_or_load` are never stored.

## Evidence

`tests/test_data_cache.py` (29 tests) + the AI-shared assertions in
`tests/test_data_integration.py`.
