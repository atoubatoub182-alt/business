# Transactional outbox — durable events

The core `EventBus` is synchronous and in-memory (handlers may
miss events after a crash). The outbox closes that gap:

## Write path

Every engine event (`_on_emit`) does two durable things, in order:

1. `BackgroundMonitor.on_event` (in-process counters, best effort),
2. `OutboxManager.publish` → **`bg_outbox` row** (`pending`,
   `next_attempt_at=now`).

State changes and their events therefore share one store — an event
cannot be lost between "task succeeded" and "somebody listened".

## Dispatch path

A dispatcher thread drains bounded batches
(`outbox_batch_size`, `outbox_poll_seconds`):

```
due rows (status pending|failed, next_attempt ≤ now)
  → claim → bus.publish(topic, payload)
  → status=delivered + delivered_at + attempt row(outcome=delivered)
```

Failures: exponential retry (`backoff_base · 2^n`, capped 60s) with
attempt rows; after `max_attempts` → `dead_lettered` status + a
`bg_dead_letters` row + `background.outbox_dead_lettered` event.
Nothing is ever silently dropped.

## Duplicate suppression

At-least-once delivery: a redelivery within a 2-second window of a
successful publish is suppressed (key = `outbox_id:topic`, recorded
**only after a successful publish** — failures never masquerade as
delivered).

## Replay

`outbox.replay(outbox_id=… | topic=…, limit=…)` re-queues
failed/dead-lettered rows (`attempts=0`) — bounded, audited via
`background.outbox_replayed`.

## Shutdown

`BackgroundModule.shutdown` performs one final `drain_once()` before
stopping the dispatcher, so events emitted right before shutdown
still reach subscribers (proven by
`test_outbox_drains_on_module_shutdown`).

## Why not publish directly?

Direct `bus.publish` during the action would crash-between-state-
and-event. The outbox makes the *state* the source of truth and
replays delivery — this is what upgrades the in-memory bus to
observable at-least-once.
