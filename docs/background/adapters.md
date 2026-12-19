# Cross-module adapters

Every adapter resolves its dependency **at execution time** through
the `TaskContext` service resolver (module-init order is
irrelevant). Failures raise `BackgroundUnavailableError` with the
service id — mapped to the `unknown`/retryable class (honest: we
cannot distinguish "not yet built" from "down" generically).

| handler | signature | services | notes |
|---------|-----------|----------|-------|
| `acquire.fetch` | `payload={request_id, instrument}` | `acquisition.engine`, `acquisition.pipeline` | orchestrates `AcquisitionRequest` via the pipeline |
| `acquire.status` | `{request_id}` | `acquisition.engine` | `acquisition.engine.status()` |
| `evidence.ingest` | `{evidence}` | `evidence.registry`, `evidence.sources` | registry add + source reliability update |
| `evidence.verify` | `{claim}` | `claims.verifier` | verifies & records when `persist=true` |
| `evidence.reassess` | `{claim_id}` | `evidence.confidence` | `assess()` re-assessment |
| `evidence.cross_check` | `{entity_id}` | `evidence.conflicts`, `sources`, `registry` | conflict detection + sources for one entity |
| `memory.ingest` | `{items}` | `memory.ingestion` | batch pipeline (validated first) |
| `memory.analyze` | `{query, scope}` | `memory.analyses`, `retrieval` | relevance + structured analysis |
| `memory.retention_cleanup` | `{dry_run}` | `memory.retention` | audited cleanup (default dry-run) |
| `ai.analyze` | `{prompt, max_tokens}` | `ai.inference`, `ai.budget` | **input validated before resolution**; budget enforced by the inference service itself |
| `data.backup` / `data.restore` / `data.verify_backup` | `{label}` / `{file}` | `data.backup` (BackupManager) | `backup_database` / `restore_database` / `verify_backup` |
| `data.integrity_check` | `{}` | `data.integrity` | integrity scan report |

All are registered **only** when their module actually activates
(this module's handlers + adapters). Payload requirements are
enforced by `validate_payload` before any service is touched.

## Error semantics

* missing module/service → `BackgroundUnavailableError` (retryable,
  bounded) — the failure names the service so operators can act;
* handler-declared domain errors (raised by the adapter) keep their
  message (truncated) and classify through `classify_failure`.
