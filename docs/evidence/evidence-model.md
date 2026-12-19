# Evidence Data Model

`EvidenceRecord` (frozen dataclass, `omar_evidence.models`):

| Field group | Fields |
|-------------|--------|
| identity | `evidence_id` (stable, unique), `version`, `fingerprint` |
| typing | `evidence_type` (14 types), `origin` (original/derived/model) |
| source | `source_id`, `source_ref` (URL/doc ref), `provider_id` |
| linkage | `acquisition_ref` (Phase 1.4 record), `instrument_id`, `parent_ids`, `related_claim_ids` |
| hashes | `raw_hash`, `normalized_hash` (sha256 hex), `content_digest` (recomputed) |
| time | `published_at`, `acquired_at`, `valid_from`, `valid_until`, `recorded_at` |
| economics | `reporting_period`, `currency`, `units` |
| content | `language`, `content_class`, `payload` (normalized dict) |
| state | `integrity_status`, `verification_status` |
| rights | `copyright`, `retention_until` |

## Evidence types → origin buckets

| origin | types |
|--------|-------|
| **original** | regulatory_filing, company_disclosure, financial_statement, market_observation, economic_indicator, central_bank_publication, official_announcement, news_metadata, research_report, historical_record, user_supplied, internal_observation |
| **derived** | derived_calculation |
| **model** | model_hypothesis |

`MODEL_HYPOTHESIS` evidence can never corroborate a claim into
`VERIFIED` (rule `r11_ai_cannot_self_verify`).

## Invariants (test-enforced)

- Timestamps must be **timezone-aware** — naive datetimes raise;
  `Z` suffixes normalize to `+00:00`.
- Hash fields must be 64-char lowercase sha256 hex.
- `fingerprint` identifies the *observation* (type+subject+metric+
  value+period) so equal observations collide and differing values
  don't — the basis for duplicate vs conflict detection.
- `payload` is a JSON mapping ≤ `max_payload_bytes` (default 256 KB);
  non-serializable content raises.
- Missing values stay `None` — never coerced to `0`.
- `currency` canonicalized to 3-letter uppercase (`usd` → `USD`).
- `integrity_ok()` recomputes `content_digest` and compares with
  `normalized_hash`; `invalidate()` sticks even when hashes match
  (deliberate retraction) until `revise()` re-establishes validity.

## Revision history

`evidence.revisions` is append-only: `created` → `content changed`
snapshots preserve every prior payload. `revise()` bumps `version`
and never overwrites history rows.

## Write idempotency

`EvidenceRegistry.record(...)` returns `(record, written)`;
identical content for the same inputs yields `written=False` and no
duplicate row.
