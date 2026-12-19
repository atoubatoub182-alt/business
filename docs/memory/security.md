# Security

## Input validation & bounds

- Retrieval: empty/oversized (>200 chars) queries and >12 terms →
  `RetrievalLimitError`; limits and pagination caps on every list
  API (`MAX_PAGE`).
- Graph: depth ≤ 12, nodes ≤ 5000, deterministic BFS — deep or
  wide graphs truncate with `truncated: true`, never crash or
  recurse unbounded.
- Entities: empty or >512-char names → `EntityValidationError`;
  facts: empty predicates → `FactValidationError`.
- Payloads validated by `omar_evidence.guard_payload` upstream of
  ingestion.

## Injection & malicious content

- FTS queries are token-quoted (`build_match_query`) — user input
  like `revenue" OR "1"="1` or `'; DROP TABLE memory_facts; --`
  is inert (tested: table intact afterwards).
- Event titles / fact values containing instructions or `<script>`
  are stored **verbatim as data** and retrieved as documents —
  never executed, never interpreted (tested).
- No dynamic SQL built from raw input anywhere in the package.

## Secrets & redaction

- `TaskContext` preferences and `KnowledgeObservation` values pass
  `omar_evidence.redact_secrets` (Bearer tokens, api_key=…,
  password=…, sk-/pk- keys) before persistence.
- Emitted events are checked for secret leakage in tests.
- The package stores no keys, tokens or credentials — by design.

## Cross-workspace isolation

- `TaskContextRepository.get/update/complete_task` require
  `workspace=`; cross-workspace access raises `PermissionError`
  (tested for read, update and completion).
- Task context is **separate** from shared knowledge: private
  preferences never appear in retrieval or context bundles.
- Durable knowledge (entities/facts/…) is the shared layer by
  design; its access policy metadata lives on collections
  (`access_policy.scope`: `shared` | `task`).

## Reference & traversal safety

- Relationship endpoints validated: memory-prefixed ids must
  exist (dangling → `RelationshipValidationError`); unknown
  prefixes in ingestion rejected as invalid records.
- Traversal and retrieval enforce bounded depth/nodes/limits —
  no unbounded graph walks or whole-DB loads.
- Untrusted content wrapping (`wrap_untrusted`) is available from
  `omar_evidence` for any text handed to the AI layer.

## Observability of mutations

Every mutation path emits a `memory.*` event (schema `memory.v1`);
cleanup and archival additionally persist audit rows.
