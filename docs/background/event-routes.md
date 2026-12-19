# Event routes — external events → background tasks

Routes turn bus traffic into durable work:

```python
mod.add_route("evidence.recorded", "evidence.reassess",
              payload_path="data", guarantee="effectively_once")
```

## Matching

The module subscribes a **wildcard** handler (`context.subscribe("*")`)
and matches `topic_pattern` with `fnmatch` against every event.
`payload_path` extracts a nested object as the task payload.

## Loop guard

Events whose topic starts with `background.` are **never routed** —
the engine's own events cannot recursively enqueue themselves
(`test_own_events_never_rerouted`).

## Effectively-once identity

Idempotency key = `route:{route_id}:{topic}:{identity}` where
identity is `payload.event_id`/`payload.id` when present, else the
content hash. Consequences (documented):

* the same `event_id` delivered twice (bus redelivery, producer
  retry) → **one** task;
* genuinely distinct events should carry distinct ids (or differ in
  content) — identical content without ids collapses (by design,
  "effectively-once by identity").

## Registration rules

* the target `task_type` must already be registered
  (`HandlerNotRegisteredError` otherwise) — routes can never point
  at arbitrary code;
* `guarantee` (`at_most_once`/`at_least_once`/`effectively_once`)
  is stored for observability (the dedup above implements
  effectively-once for route-created tasks);
* `add_route` is audited (`route.added`); `remove_route` deletes
  the row (bounded, returns False if absent).

## Failure isolation

Route handling runs inside the bus subscriber — any exception is
swallowed per-event (logged via monitor) so **routing never breaks
the publisher** of the original event.
