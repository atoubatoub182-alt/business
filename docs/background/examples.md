# Examples — 17 runnable scripts

`examples.py` (same folder) builds the **component stack only** —
no network, deterministic — and runs every example:

```bash
python3 docs/background/examples.py        # all 17, prints progress
```

| # | Example | Shows |
|---|---------|-------|
| 1 | submit & complete | admission → claim → result |
| 2 | payload validation | required-field rejection, no crash |
| 3 | idempotent submission | duplicate key → same task |
| 4 | priority execution | HIGH before LOW (ordering) |
| 5 | cancel queued | QUEUED → CANCELLED |
| 6 | retry then success | transient failure, bounded backoff |
| 7 | dead-letter after exhaustion | attempts == max, manual retry |
| 8 | one-time schedule | fires once, idempotency `sched:` key |
| 9 | daily tz-aware computation | next local occurrence in UTC |
| 10 | missed-run policies | SKIP vs RUN_ONCE vs CATCH_UP_BOUNDED |
| 11 | sequential workflow | deps order, durable output |
| 12 | conditional step | declarative condition, skip path |
| 13 | fan-out / fan-in | bounded children, aggregate result |
| 14 | stop_on_failure | blocked workflow, no fake success |
| 15 | outbox → EventBus | durable event, delivered once |
| 16 | event route → task | effectively-once by event identity |
| 17 | recovery + health | honest report and health transition |

Each example prints PASS/FAIL lines; the script exits non-zero on
any failure.
