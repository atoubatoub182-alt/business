# Context Management

`omar_ai.context.ContextManager` stores conversations and builds the
sendable message list under hard budgets. **Isolation is the first
rule**: nothing is ever mixed between namespaces.

## Isolation

```python
ns = ContextManager.make_namespace("alice")                    # user:alice
ns = ContextManager.make_namespace("alice", sensitivity="sensitive")
```

* Every conversation lives under `(namespace, conversation_id)`.
* Cross-namespace access raises `ContextIsolationError` — even when
  two users pick the **same conversation id**, their histories never
  merge (tested).
* `user:…:sensitive` namespaces are additionally **never cached**
  (the cache rejects them regardless of policy configuration).
* `ContextPolicy.sensitive_prefixes` can mark further prefixes.

## Conversation lifecycle

```python
ctx.create(ns, "c1", ttl_seconds=300)      # default TTL 3600 s
ctx.add_message(ns, "c1", Message.user("hi"), touch_ttl=False)
ctx.set_task_context(ns, "c1", {"goal": "draft"})
ctx.set_module_context(ns, "c1", {"invoice": "…"})
ctx.delete(ns, "c1");  ctx.purge_expired()
```

Expiration: accessing an expired conversation raises
`ContextExpiredError` (and removes it); `purge_expired()` sweeps
lazily. Per-message aging is available via
`ContextPolicy.message_max_age_seconds` (0 = disabled) — older
messages are dropped during selection and counted in
`ContextSelection.expired_dropped`.

## Budgeted history selection

`select_history(ns, cid, budget_tokens=…, query=…)`:

1. Drop messages older than `message_max_age_seconds` (expired).
2. Score messages — relevance (recency-decayed token overlap) when a
   query is given, recency otherwise.
3. Zero-overlap messages below `relevance_floor` are filtered
   (`relevance_filtered`).
4. Best-scoring messages are kept until the token budget is full,
   restored to chronological order (`dropped_messages` for the rest).
5. If nothing fits, the newest message is **compressed** (truncated to
   the budget) so the model always has at least one turn.

## Building the final message list

```python
messages, sel = ctx.build_messages(
    namespace=ns, conversation_id="c1",
    system_text=system, task_text=task,
    user_input=question, external_data=document,
    query=None, budget_tokens=4_000,
)
```

Allocation: external data gets `external_fraction` of the budget
(truncated to fit), history gets the remainder via `select_history`;
system/task are always included intact (trusted instructions are never
dropped). External data is wrapped in the injection markers (see
Prompt Management).

## Bounds

* `max_conversations` (LRU-ish eviction by last access),
* `max_messages_per_conversation` (oldest half dropped on overflow),
* all state per-manager → per-engine (no globals).

`snapshot()` reports conversations, namespaces and budget for
diagnostics.
