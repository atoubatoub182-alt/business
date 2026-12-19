# Provenance & Audit

Companion to [versioning.md](versioning.md): immutable audit events
and source attribution answering — *who changed what, when, from
which source, and which version did my analysis use?*

## Audit events

```python
prov = engine.get_service("data.provenance")

ev = prov.audit(
    "analysis.run",
    namespace="finance",
    entity_type="report",
    entity_id="pnl-2026-12",
    actor="analyst-1",
    details={"version_used": 3, "rows": 1820},
    correlation_id="run-abc-123",
)
prov.audit_events(namespace="finance", action="analysis.run", limit=50)
prov.audit_events_for("report", "pnl-2026-12")
```

Properties (tested):

- **append-only** — no update/delete API on audit rows; `seq` is a
  monotonic primary key;
- **redacted on emit** — payloads pass through `redact_payload`
  (the shared `omar_ai.redaction` implementation) *inside the store*
  before reaching the EventBus, so registered secrets in `details`
  never leave the process unredacted;
- **structured** — namespace, action, entity, actor, `recorded_at`
  (ingestion time, UTC ISO-8601), correlation id for stitching
  across modules.

## Source attribution

Every version carries `source` (feed/system), `actor` (operator or
service) and `created_at`. Combined with `correlation_id` you can
reconstruct: *this analysis rested on version 3, written at
2026-12-18T10:00:00+00:00 from source `ledger-import`, last changed
by `analyst-1`.*

## Event time discipline

Audit `recorded_at` is **always** ingestion time. Financial event
time travels on the version (`event_time`, see versioning.md) and is
never overwritten by "now".

## Events on the bus

The store emits through the module's redacting `_emit`:

- `data.audit.recorded` — every audit row;
- `data.migration.applied` — migration runner;
- `data.module.activated` / `suspended` / `resumed` — lifecycle.

Subscribe with `engine.events.subscribe("data.*", handler)` —
handlers receive a single `Event(topic, payload, source, timestamp,
sequence)`.

## Evidence

`tests/test_data_versioning.py` (audit subset) — append-only
enforcement, redaction of registered secrets, correlation queries;
integration wiring asserted in `tests/test_data_integration.py`.
