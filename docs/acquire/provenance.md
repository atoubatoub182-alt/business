# Provenance (via omar_data)

`ProvenanceAttacher` is a **thin adapter** over Phase 1.3's
`omar_data.ProvenanceStore`. No second history/lineage implementation
exists in `omar_acquire`.

## What one acquired record records

```json
{
  "entity_type": "acq:market_data",
  "entity_id": "equity:NASDAQ:AAPL|1d|2026-12-18T00:00:00+00:00",
  "namespace": "acquisition",
  "version": 1,
  "payload": {
    "payload": { "…normalized record…" },
    "provider_id": "mock",
    "source_ref": "mock://quotes",
    "retrieved_at": "2026-12-19T10:00:00+00:00",
    "original_timestamp": "2026-12-19T09:59:00+00:00",
    "data_latency": "delayed",
    "quality": "VALIDATED",
    "content_hash": "…sha256…",
    "instrument_id": "equity:NASDAQ:AAPL"
  },
  "source": "mock",
  "actor": "provider:mock",
  "occurred_at": "…original data time…",
  "recorded_at": "…now…"
}
```

## Guarantees

* **No phantom versions**: identical content re-acquired returns the
  existing version (`record` skips when the content hash is unchanged).
* **Changed content → new version** with `parent_hash` lineage.
* **Which version supported my analysis?**
  `attacher.which_version_used(category, record_key, version)` returns
  source, timestamps, hash and payload of exactly that version.
* **Lineage**: `attacher.lineage(category, record_key)` → ordered
  `VersionRecord`s (omar_data raises `LINEAGE_BROKEN` on gaps).
* **Audit**: `attacher.audit(action, details=…, correlation_id=…)`
  writes into the shared omar_data audit log
  (`data.audit.recorded` event).

## Failure behaviour

Provenance writing happens **after** persistence. If the attacher
raises (store hiccup), the acquired data already stored is kept —
provenance failure never destroys records (pipeline catches and
continues; the event stream still carries provider/quality info).

## Integration

The module resolves `data.provenance` from the CoreEngine at startup
and registers the attacher as `acquisition.provenance`. Tests assert
`isinstance(attacher.inner, omar_data.ProvenanceStore)` — the adapter
wraps, never reimplements.
