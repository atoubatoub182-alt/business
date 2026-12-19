# Architecture

## Components

```
BackgroundModule (module.py)          ← lifecycle, facade, wiring
├── BackgroundConfig (config.py)      ← validated settings
├── BackgroundStore (store.py)        ← 15 tables + atomic SQL
├── TaskRegistry (registry.py)        ← the ONLY path to code execution
├── QueueManager (queues.py)          ← admission control, fairness
├── TaskExecutor (executor.py)        ← claim → run → durable result
├── WorkerManager (workers.py)        ← supervised thread pool
├── Scheduler (scheduler.py)          ← due-work loop + retry promotion
├── WorkflowEngine (workflows.py)     ← DAG advance on terminal tasks
├── OutboxManager (outbox.py)         ← durable events → EventBus
├── RecoveryManager (recovery.py)     ← startup crash recovery
├── BackgroundMonitor (monitor.py)    ← metrics + honest health
└── adapters.py                       ← cross-module handlers
```

## Data flow (one task)

1. `submit()` → registry validation (handler + payload schema) →
   `QueueManager.enqueue` (capacity/idempotency/payload checks) →
   `CREATED → QUEUED` row committed.
2. Worker loop picks the queue (round-robin) and the task
   (priority + aging + FIFO) → atomic `claim` (lease token +
   fencing generation, `QUEUED → CLAIMED`).
3. `CLAIMED → RUNNING`; handler runs in an inner thread with the
   deadline enforced at the join boundary; heartbeats extend the
   lease.
4. Result persisted **before** `RUNNING → SUCCEEDED`; failure is
   classified → `RETRY_WAIT` (bounded backoff) / `FAILED` /
   `DEAD_LETTERED` / `CANCELLED`.
5. Terminal tasks advance owning workflows; every state change also
   writes an outbox row (same store) which the dispatcher publishes
   to the core `EventBus`.

## Threading model (honest)

* N worker threads (config `worker_count`) share one process —
  Python threads: I/O overlap yes, CPU parallelism no (GIL).
* Each handler executes in its own inner thread so the executor can
  enforce `timeout_seconds` at `join()`; a timed-out thread is
  signalled cooperatively and abandoned (see limitations.md).
* Scheduler, outbox dispatcher and heartbeats are daemon threads;
  all stop gracefully (bounded) on shutdown.
* SQLite access goes through `omar_data`'s thread-local connections;
  writers serialize at the database — claims are atomic transactions.

## Persistence

No second engine: everything lives in `omar_data` tables under the
`background` namespace (see persistence.md).
