# Persistence, Versioning & Integrity

All twelve tables are created via the existing `omar_data`
`RepositoryFactory` (namespace `evidence`) — **no second database
abstraction**, full compatibility with Phase 1.3 backup/restore and
page limits.

## Schemas

| Table | PK | Purpose |
|-------|----|---------|
| `evidence_records` | evidence_id | current evidence rows (+ indexes on source/fingerprint/published/acquired/instrument/type) |
| `evidence_claims` | claim_id | claims (+ subject/status/category indexes) |
| `evidence_sources` | source_id | source profiles (`is_primary` column — SQL keyword avoided) |
| `evidence_source_deps` | dep_id | declared upstream dependencies |
| `evidence_reliability` | obs_id | per-dimension observations |
| `evidence_independence` | pair_id | pairwise independence declarations |
| `evidence_edges` | edge_id | graph edges (+ **unique** (from,to,rel) index) |
| `evidence_assessments` | assessment_id | immutable verification assessments |
| `evidence_conflicts` | conflict_id | conflicts + state + history |
| `evidence_revisions` | revision_id | append-only version snapshots (evidence & claims) |
| `evidence_snapshots` | snapshot_id | as-of evidence snapshots + digest |
| `evidence_policies` | policy_id (`kind@version`) | versioned policy definitions |

## Guarantees

- **Idempotent writes**: identical evidence content → `written=False`
  (content digest comparison); assessments keyed by
  hash(claim, as_of, status, rules) → re-runs don't duplicate; edges
  idempotent by (from, to, rel).
- **Append-only history**: `evidence_revisions` + `claim.history` +
  `conflict.history` — updates never destroy prior payloads
  (tests assert the original value survives revisions).
- **Stable identifiers**: ids are content-derived hashes →
  reproducible across runs.
- **Referential honesty**: graph `integrity_check()` reports missing
  nodes; verification reports list missing referenced evidence.
- **Bounded queries**: all list APIs cap at 500 rows/page (and the
  underlying `ResourceLimits` rejects >1000).
- **Restart safety**: evidence, claims, sources, assessments,
  conflicts, policies survive engine restart (test: fresh engine on
  the same SQLite file reads everything back).
- **Backup/recovery compatibility**: tables live in the same
  `omar-data.sqlite3` handled by `omar_data.backup`.

## Migrations

Schemas are registered idempotently (`CREATE IF NOT EXISTS` through
`RepositoryFactory.create`). Future column additions follow the
Phase 1.3 `MigrationRegistry` pattern (`register_migrations`) — no
ad-hoc ALTERs.

## Audit

`EvidenceAuditService` delegates to `data.provenance.audit()` under
namespace `evidence` — one audit log for the platform, correlation
ids included, details secret-redacted. Missing backend → honest
`available=False` no-op (never a fake success).
