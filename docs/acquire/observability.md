# Observability

## AcquireMonitor

Thread-safe counters/latency/job history behind one snapshot:

```python
monitor = engine.get_service("acquisition.monitor")
monitor.snapshot()
```

```json
{
  "counters": {"requests.ok": 12, "requests.failed": 1,
               "rate_limited": 2, "conflicts": 1, …},
  "providers": {
    "mock": {"status": "OPERATIONAL", "calls": 12, "errors": 0,
             "throttled": 0, "latency_p50_ms": 0.9,
             "latency_p95_ms": 2.1}
  },
  "categories": {"records_ok": {"market_data": 12},
                 "failures": {"market_data": 1}},
  "success_rate": 1.0,
  "quality": {"VALIDATED": 12},
  "cache": {"hits": 4, "misses": 8, "hit_rate": 0.3333},
  "rate_limited": 2,
  "conflicts": 1,
  "freshness": {"stale_keys": 0},
  "jobs": [{"job_id": "job-…", "status": "COMPLETED", …}]
}
```

* Latency percentiles come from a **bounded reservoir (512 samples)**
  — memory stays flat under load.
* Job history deque capped (`history=200` default).
* Snapshots contain counts/statuses only — **no payload bodies, no
  secrets** (test-enforced).

## Module health

```python
acq.health()  # ModuleHealth(OK, details={providers: {...},
              # instruments, requests_ok/failed, rate_limited,
              # conflicts, freshness_stale_keys, cache_hit_rate})
```

Per-provider honesty lives in `details.providers` (e.g. keyless
adapters `IMPLEMENTED` until first success) — the module being OK
never implies providers are live.

## Provider dashboard

```python
acq.status_report()
# per provider: status, usable, reasons, health
# (last_success_at, consecutive_failures, totals),
# is_configured, verification {docs_url, docs_verified_on,
# live_verified, live_note}
```

## Events (correlation IDs everywhere)

| Topic | Emitted by |
|-------|-----------|
| `acquisition.module.started/activated/suspended/resumed/stopped/start_failed` | module lifecycle |
| `acquisition.started/completed/partial/failed` | job boundaries |
| `data.updated` | successful request |
| `data.quality_warning` | non-clean quality status |
| `data.conflict_detected` | cross-source disagreement |
| `data.became_stale` | freshness hook |
| `provider.status_changed` | activation seed + transitions |

All payloads carry `correlation_id` where applicable; event handler
exceptions are isolated from the pipeline.
