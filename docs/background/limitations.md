# Honest limitations

1. **GIL — no CPU parallelism.** Worker threads overlap I/O; CPU-
   bound handlers serialize. Heavy compute belongs in a separate
   process pool (future phase) — we don't pretend otherwise.
2. **Orphan threads on timeout.** Python threads cannot be killed;
   a timed-out handler is abandoned (cooperative cancel signal,
   fenced by generation so its late writes are rejected). A
   genuinely stuck native call keeps occupying an OS thread until
   it returns.
3. **In-memory EventBus semantics.** The core bus delivers
   synchronously to current subscribers; subscribers that miss an
   event (not yet subscribed) are not retroactively served. The
   outbox upgrades *engine-emitted* events to durable at-least-once
   delivery — it cannot upgrade arbitrary module emissions.
4. **Single-node execution.** No distributed workers, no leader
   election. Fencing tokens protect against stale writers inside
   one process (and stale rows across restarts) — not against two
   live schedulers in different processes.
5. **SQLite write serialization.** All writers queue on the
   database lock (WAL readers don't block). Fine at OMAR scale;
   not a horizontally-scalable queue.
6. **Effectively-once by identity.** Route dedup is only as good as
   event identity: identical payloads without ids collapse
   (documented in event-routes.md).
7. **Backoff is local.** Retries wait inside this engine; there is
   no cross-engine coordination of rate limits beyond what
   providers report (`retry_after` respected) and what
   `ai.budget` enforces before inference.
8. **Cancel is cooperative.** No preemption; a handler that ignores
   `ctx.cancelled` runs to completion (its result wins the race
   honestly).
9. **Clock dependence.** Scheduling and leases use the wall clock
   (UTC). Stepping the clock backward delays due work; forward
   jumps can expire leases early (recovery re-queues safely).
10. **Process-level only.** `os.fork`-style environments (some
    notebook/sandbox hosts) were not the target; threads are
    created at activation.
