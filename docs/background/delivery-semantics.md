# Delivery semantics — explicit, not implied

| path | guarantee | mechanism |
|------|-----------|-----------|
| task submission | **at-most-once per idempotency key** | unique key ⇒ duplicate returns the original |
| task execution | **at-least-once for `idempotent`**, **at-most-once for `at_most_once`**, **exactly-once attempt loop for `pure`** | declared `side_effect` + retry rules + recovery refusal to replay `at_most_once` |
| task result | **exactly-once visible** | result committed before `SUCCEEDED`; fencing blocks stale writers |
| state transitions | **exactly-once per (task, version)** | guarded UPDATE + transition validation + ledger |
| EventBus from actions | **at-least-once, bounded duplicates** | transactional outbox + 2s post-success dedup + bounded attempts |
| event routes → tasks | **effectively-once** | idempotency `route:{id}:{topic}:{identity}` |
| scheduled fires | **at-most-once per planned instant** | idempotency `sched:{sid}:{planned}` + overlap guard |
| workflow node execution | **at-least-once per attempt** (crash may relaunch a ready node) | idempotency `wf:{wid}:{key}:a{attempt}` — completed nodes never re-run |
| compensation | **at-least-once** | `wf:{wid}:comp:{key}` keys |

## What we do NOT claim

* exactly-once end-to-end across process crashes for arbitrary
  handlers (impossible without handler cooperation — hence
  `side_effect` declarations);
* cross-module transactional consistency (outbox closes the
  *event* gap, not multi-module DB transactions);
* real-time latency (poll-based dispatch; tick-driven).

Every claim above is exercised by named tests in
`tests/test_background_reliability.py` and the fault-injection
suite.
