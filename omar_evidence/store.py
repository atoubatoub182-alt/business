"""Persistence for the Evidence & Truth Infrastructure.

All tables are created through the existing ``omar_data``
``RepositoryFactory`` (namespace ``evidence``) — no second database
abstraction.  Writes are idempotent where the mission requires it
(evidence/claims keyed by stable ids + content hashes), and historical
rows are append-only (revisions, conflict history, assessments).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Mapping, Sequence

from omar_data import FilterOp, FilterSpec, SortSpec
from omar_data.module import RepositoryFactory
from omar_data.repository import Repository
from omar_data.schema import json_safe
from omar_data.types import ColumnDef, IndexDef, TableSchema
from omar_data.versioning import content_hash, utcnow_iso

from .errors import EvidenceValidationError
from .models import (
    ClaimRecord,
    ConflictRecord,
    EvidenceEdge,
    EvidenceRecord,
    SourceProfile,
    VerificationAssessment,
    iso,
)
from .types import ConflictState

__all__ = ["SCHEMAS", "EvidenceStore", "NAMESPACE"]

NAMESPACE = "evidence"

_MAX_PAGE = 500


def _json(value: Any) -> str:
    return json.dumps(json_safe(value), sort_keys=True, ensure_ascii=False)


def _loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# schemas
# ---------------------------------------------------------------------------

def _t(name: str, *cols: ColumnDef, indexes: Sequence[IndexDef] = ()) -> TableSchema:
    return TableSchema(
        name=name,
        columns=(
            ColumnDef("namespace", "TEXT", nullable=False),
            *cols,
        ),
        indexes=tuple(indexes),
    )


SCHEMAS: tuple[TableSchema, ...] = (
    _t(
        "evidence_records",
        ColumnDef("evidence_id", "TEXT", primary_key=True),
        ColumnDef("evidence_type", "TEXT", nullable=False),
        ColumnDef("source_id", "TEXT", nullable=False),
        ColumnDef("provider_id", "TEXT"),
        ColumnDef("instrument_id", "TEXT"),
        ColumnDef("acquisition_ref", "TEXT"),
        ColumnDef("source_ref", "TEXT"),
        ColumnDef("fingerprint", "TEXT", nullable=False),
        ColumnDef("raw_hash", "TEXT"),
        ColumnDef("normalized_hash", "TEXT"),
        ColumnDef("published_at", "TEXT"),
        ColumnDef("acquired_at", "TEXT", nullable=False),
        ColumnDef("valid_from", "TEXT"),
        ColumnDef("valid_until", "TEXT"),
        ColumnDef("reporting_period", "TEXT"),
        ColumnDef("currency", "TEXT"),
        ColumnDef("units", "TEXT"),
        ColumnDef("language", "TEXT"),
        ColumnDef("content_class", "TEXT", nullable=False),
        ColumnDef("integrity_status", "TEXT", nullable=False),
        ColumnDef("verification_status", "TEXT", nullable=False),
        ColumnDef("parent_ids", "TEXT"),
        ColumnDef("related_claim_ids", "TEXT"),
        ColumnDef("version", "INTEGER", nullable=False, default=1),
        ColumnDef("copyright", "TEXT"),
        ColumnDef("retention_until", "TEXT"),
        ColumnDef("recorded_at", "TEXT"),
        ColumnDef("payload", "TEXT", nullable=False),
        ColumnDef("content_digest", "TEXT", nullable=False),
        indexes=(
            IndexDef(("source_id",), name="ix_evid_source"),
            IndexDef(("fingerprint",), name="ix_evid_fingerprint"),
            IndexDef(("published_at",), name="ix_evid_published"),
            IndexDef(("acquired_at",), name="ix_evid_acquired"),
            IndexDef(("instrument_id",), name="ix_evid_instrument"),
            IndexDef(("evidence_type",), name="ix_evid_type"),
        ),
    ),
    _t(
        "evidence_claims",
        ColumnDef("claim_id", "TEXT", primary_key=True),
        ColumnDef("text", "TEXT", nullable=False),
        ColumnDef("category", "TEXT", nullable=False),
        ColumnDef("subject", "TEXT", nullable=False),
        ColumnDef("predicate", "TEXT", nullable=False),
        ColumnDef("value", "TEXT"),
        ColumnDef("units", "TEXT"),
        ColumnDef("currency", "TEXT"),
        ColumnDef("period_start", "TEXT"),
        ColumnDef("period_end", "TEXT"),
        ColumnDef("created_at", "TEXT", nullable=False),
        ColumnDef("evaluated_at", "TEXT"),
        ColumnDef("supporting_ids", "TEXT"),
        ColumnDef("contradicting_ids", "TEXT"),
        ColumnDef("confidence", "TEXT"),
        ColumnDef("verification_status", "TEXT", nullable=False),
        ColumnDef("dependencies", "TEXT"),
        ColumnDef("derivation_method", "TEXT", nullable=False),
        ColumnDef("version", "INTEGER", nullable=False, default=1),
        ColumnDef("history", "TEXT"),
        ColumnDef("extraction", "TEXT"),
        indexes=(
            IndexDef(("subject",), name="ix_claim_subject"),
            IndexDef(("verification_status",), name="ix_claim_status"),
            IndexDef(("category",), name="ix_claim_category"),
        ),
    ),
    _t(
        "evidence_sources",
        ColumnDef("source_id", "TEXT", primary_key=True),
        ColumnDef("source_type", "TEXT", nullable=False),
        ColumnDef("organization", "TEXT"),
        ColumnDef("official", "INTEGER"),
        ColumnDef("is_primary", "INTEGER"),
        ColumnDef("owner", "TEXT"),
        ColumnDef("upstream_source_ids", "TEXT"),
        ColumnDef("categories", "TEXT"),
        ColumnDef("publication_behavior", "TEXT"),
        ColumnDef("limitations", "TEXT"),
        ColumnDef("notes", "TEXT"),
        ColumnDef("metadata_version", "INTEGER", nullable=False, default=1),
        ColumnDef("created_at", "TEXT"),
        ColumnDef("updated_at", "TEXT"),
    ),
    _t(
        "evidence_source_deps",
        ColumnDef("dep_id", "TEXT", primary_key=True),
        ColumnDef("source_id", "TEXT", nullable=False),
        ColumnDef("upstream_id", "TEXT", nullable=False),
        ColumnDef("confidence", "TEXT", nullable=False),
        ColumnDef("basis", "TEXT", nullable=False),
        ColumnDef("observed_at", "TEXT", nullable=False),
        indexes=(
            IndexDef(("source_id",), name="ix_dep_source"),
        ),
    ),
    _t(
        "evidence_reliability",
        ColumnDef("obs_id", "TEXT", primary_key=True),
        ColumnDef("source_id", "TEXT", nullable=False),
        ColumnDef("dimension", "TEXT", nullable=False),
        ColumnDef("value", "TEXT"),
        ColumnDef("kind", "TEXT", nullable=False),
        ColumnDef("note", "TEXT"),
        ColumnDef("observed_at", "TEXT", nullable=False),
        indexes=(
            IndexDef(("source_id", "dimension"), name="ix_rel_src_dim"),
        ),
    ),
    _t(
        "evidence_independence",
        ColumnDef("pair_id", "TEXT", primary_key=True),
        ColumnDef("source_a", "TEXT", nullable=False),
        ColumnDef("source_b", "TEXT", nullable=False),
        ColumnDef("state", "TEXT", nullable=False),
        ColumnDef("basis", "TEXT"),
        ColumnDef("shared", "TEXT"),
        ColumnDef("observed_at", "TEXT", nullable=False),
        indexes=(
            IndexDef(("source_a",), name="ix_indep_a"),
            IndexDef(("source_b",), name="ix_indep_b"),
        ),
    ),
    _t(
        "evidence_edges",
        ColumnDef("edge_id", "TEXT", primary_key=True),
        ColumnDef("from_id", "TEXT", nullable=False),
        ColumnDef("to_id", "TEXT", nullable=False),
        ColumnDef("rel_type", "TEXT", nullable=False),
        ColumnDef("metadata", "TEXT"),
        ColumnDef("created_at", "TEXT"),
        indexes=(
            IndexDef(("from_id",), name="ix_edge_from"),
            IndexDef(("to_id",), name="ix_edge_to"),
            IndexDef(("from_id", "to_id", "rel_type"), unique=True,
                     name="ux_edge_triple"),
        ),
    ),
    _t(
        "evidence_assessments",
        ColumnDef("assessment_id", "TEXT", primary_key=True),
        ColumnDef("claim_id", "TEXT", nullable=False),
        ColumnDef("status", "TEXT", nullable=False),
        ColumnDef("as_of", "TEXT", nullable=False),
        ColumnDef("assessed_at", "TEXT", nullable=False),
        ColumnDef("policy_version", "TEXT", nullable=False),
        ColumnDef("dimensions", "TEXT"),
        ColumnDef("rules_applied", "TEXT"),
        ColumnDef("considered_ids", "TEXT"),
        ColumnDef("excluded", "TEXT"),
        ColumnDef("uncertainty", "TEXT"),
        ColumnDef("needed", "TEXT"),
        ColumnDef("independence", "TEXT"),
        ColumnDef("conflicts", "TEXT"),
        ColumnDef("supporting_ids", "TEXT"),
        ColumnDef("contradicting_ids", "TEXT"),
        ColumnDef("report", "TEXT"),
        ColumnDef("correlation_id", "TEXT"),
        indexes=(
            IndexDef(("claim_id", "assessed_at"), name="ix_assess_claim"),
        ),
    ),
    _t(
        "evidence_conflicts",
        ColumnDef("conflict_id", "TEXT", primary_key=True),
        ColumnDef("category", "TEXT", nullable=False),
        ColumnDef("severity", "TEXT", nullable=False),
        ColumnDef("state", "TEXT", nullable=False),
        ColumnDef("subject", "TEXT", nullable=False),
        ColumnDef("metric", "TEXT"),
        ColumnDef("period", "TEXT"),
        ColumnDef("detected_at", "TEXT", nullable=False),
        ColumnDef("updated_at", "TEXT"),
        ColumnDef("comparability", "TEXT"),
        ColumnDef("competing_evidence", "TEXT"),
        ColumnDef("competing_claims", "TEXT"),
        ColumnDef("resolution", "TEXT"),
        ColumnDef("history", "TEXT"),
        indexes=(
            IndexDef(("state",), name="ix_conf_state"),
            IndexDef(("subject",), name="ix_conf_subject"),
        ),
    ),
    _t(
        "evidence_revisions",
        ColumnDef("revision_id", "TEXT", primary_key=True),
        ColumnDef("entity_type", "TEXT", nullable=False),
        ColumnDef("entity_id", "TEXT", nullable=False),
        ColumnDef("version", "INTEGER", nullable=False),
        ColumnDef("payload_hash", "TEXT", nullable=False),
        ColumnDef("change_summary", "TEXT"),
        ColumnDef("snapshot", "TEXT"),
        ColumnDef("created_at", "TEXT", nullable=False),
        indexes=(
            IndexDef(("entity_type", "entity_id"), name="ix_rev_entity"),
        ),
    ),
    _t(
        "evidence_snapshots",
        ColumnDef("snapshot_id", "TEXT", primary_key=True),
        ColumnDef("subject", "TEXT", nullable=False),
        ColumnDef("as_of", "TEXT", nullable=False),
        ColumnDef("mode", "TEXT", nullable=False),
        ColumnDef("evidence_ids", "TEXT", nullable=False),
        ColumnDef("digest", "TEXT", nullable=False),
        ColumnDef("created_at", "TEXT", nullable=False),
        indexes=(
            IndexDef(("subject", "as_of"), name="ix_snap_subject"),
        ),
    ),
    _t(
        "evidence_policies",
        ColumnDef("policy_id", "TEXT", primary_key=True),
        ColumnDef("kind", "TEXT", nullable=False),
        ColumnDef("version", "TEXT", nullable=False),
        ColumnDef("definition", "TEXT", nullable=False),
        ColumnDef("created_at", "TEXT", nullable=False),
        indexes=(
            IndexDef(("kind", "version"), unique=True,
                     name="ux_policy_kind_version"),
        ),
    ),
)


# ---------------------------------------------------------------------------
# store
# ---------------------------------------------------------------------------

class EvidenceStore:
    """Thin typed layer over twelve ``omar_data`` repositories."""

    def __init__(
        self,
        repositories: RepositoryFactory,
        *,
        namespace: str = NAMESPACE,
    ) -> None:
        self._repos: dict[str, Repository] = {}
        self._factory = repositories
        self._namespace = namespace

    # -- repo plumbing -----------------------------------------------------
    def _repo(self, schema: TableSchema) -> Repository:
        key = schema.name
        repo = self._repos.get(key)
        if repo is None:
            repo = self._factory.create(schema, namespace=self._namespace)
            self._repos[key] = repo
        return repo

    @property
    def namespace(self) -> str:
        return self._namespace

    def ensure_schemas(self) -> list[str]:
        """Create every table (idempotent DDL via repository factory)."""
        return [s.name for s in SCHEMAS if self._repo(s) is not None]

    def counts(self) -> dict[str, int]:
        """Row counts per table (namespace-scoped) — health/metrics."""
        return {schema.name: self._repo(schema).count()
                for schema in SCHEMAS}

    # -- evidence ----------------------------------------------------------
    def put_evidence(self, record: EvidenceRecord) -> bool:
        """Insert or update one evidence row.

        Returns ``True`` when content changed (new version written +
        revision appended), ``False`` for an identical re-write.
        """
        repo = self._repo(SCHEMAS[0])
        digest = record.content_digest
        existing = repo.get(record.evidence_id)
        row = {
            "evidence_id": record.evidence_id,
            "evidence_type": record.evidence_type.value,
            "source_id": record.source_id,
            "provider_id": record.provider_id,
            "instrument_id": record.instrument_id,
            "acquisition_ref": record.acquisition_ref,
            "source_ref": record.source_ref,
            "fingerprint": record.fingerprint,
            "raw_hash": record.raw_hash,
            "normalized_hash": record.normalized_hash,
            "published_at": iso(record.published_at),
            "acquired_at": iso(record.acquired_at),
            "valid_from": iso(record.valid_from),
            "valid_until": iso(record.valid_until),
            "reporting_period": record.reporting_period,
            "currency": record.currency,
            "units": record.units,
            "language": record.language,
            "content_class": record.content_class.value,
            "integrity_status": record.integrity_status.value,
            "verification_status": record.verification_status.value,
            "parent_ids": _json(list(record.parent_ids)),
            "related_claim_ids": _json(list(record.related_claim_ids)),
            "version": record.version,
            "copyright": record.copyright,
            "retention_until": iso(record.retention_until),
            "recorded_at": iso(record.recorded_at),
            "payload": _json(dict(record.payload)),
            "content_digest": digest,
        }
        if existing is None:
            repo.insert(row)
            self.add_revision(
                "evidence", record.evidence_id, record.version, digest,
                change_summary="created", snapshot=dict(record.as_dict()))
            return True
        if existing.get("content_digest") == digest:
            return False
        new_version = int(existing.get("version") or 1) + 1
        row["version"] = new_version
        repo.update(record.evidence_id, row)
        self.add_revision(
            "evidence", record.evidence_id, new_version, digest,
            change_summary="content changed",
            snapshot=dict(record.as_dict()))
        return True

    def get_evidence(self, evidence_id: str) -> EvidenceRecord | None:
        row = self._repo(SCHEMAS[0]).get(evidence_id)
        return self._evidence_from_row(row) if row else None

    @staticmethod
    def _evidence_from_row(row: Mapping[str, Any]) -> EvidenceRecord:
        data = dict(row)
        data["payload"] = _loads(row.get("payload"), {})
        data["parent_ids"] = _loads(row.get("parent_ids"), [])
        data["related_claim_ids"] = _loads(row.get("related_claim_ids"), [])
        return EvidenceRecord.from_dict(data)

    def find_evidence_by_fingerprint(
        self, fingerprint: str, *, limit: int = _MAX_PAGE
    ) -> list[EvidenceRecord]:
        rows = self._repo(SCHEMAS[0]).list(
            filters=(FilterSpec("fingerprint", FilterOp.EQ, fingerprint),),
            sorts=(SortSpec("acquired_at"),),
            limit=limit,
        )
        return [self._evidence_from_row(r) for r in rows]

    def query_evidence(
        self,
        *,
        evidence_type: str | None = None,
        source_id: str | None = None,
        instrument_id: str | None = None,
        published_before: datetime | None = None,
        acquired_before: datetime | None = None,
        valid_at: datetime | None = None,
        limit: int = _MAX_PAGE,
        offset: int = 0,
    ) -> list[EvidenceRecord]:
        """Bounded evidence query used by retrieval + temporal paths.

        ISO-8601 UTC strings compare lexicographically, so the
        ``published_before``/``acquired_before`` cutoffs are exact
        look-ahead guards when expressed as ``…+00:00`` strings.
        """
        limit = max(1, min(int(limit), _MAX_PAGE))
        filters: list[FilterSpec] = []
        if evidence_type:
            filters.append(FilterSpec("evidence_type", FilterOp.EQ,
                                      evidence_type))
        if source_id:
            filters.append(FilterSpec("source_id", FilterOp.EQ, source_id))
        if instrument_id:
            filters.append(FilterSpec("instrument_id", FilterOp.EQ,
                                      instrument_id))
        if published_before is not None:
            filters.append(FilterSpec("published_at", FilterOp.LTE,
                                      iso(published_before)))
            filters.append(FilterSpec("published_at", FilterOp.NOT_NULL))
        if acquired_before is not None:
            filters.append(FilterSpec("acquired_at", FilterOp.LTE,
                                      iso(acquired_before)))
        if valid_at is not None:
            when = iso(valid_at)
            filters.append(FilterSpec("valid_from", FilterOp.NOT_NULL))
            # valid_from <= when  (valid_until checked post-filter)
            filters.append(FilterSpec("valid_from", FilterOp.LTE, when))
        rows = self._repo(SCHEMAS[0]).list(
            filters=tuple(filters),
            sorts=(SortSpec("published_at"), SortSpec("acquired_at"),
                   SortSpec("evidence_id")),
            limit=limit,
            offset=offset,
        )
        out = [self._evidence_from_row(r) for r in rows]
        if valid_at is not None:
            out = [e for e in out
                   if e.valid_until is None or e.valid_until >= valid_at]
        return out

    def add_evidence_claim_link(self, evidence_id: str,
                                claim_id: str) -> bool:
        """Append a claim id to evidence.related_claim_ids in place."""
        repo = self._repo(SCHEMAS[0])
        row = repo.get(evidence_id)
        if row is None:
            return False
        links = _loads(row.get("related_claim_ids"), [])
        if claim_id in links:
            return False
        links.append(claim_id)
        repo.update(evidence_id,
                    {"related_claim_ids": _json(links)})
        return True

    def set_evidence_status(
        self,
        evidence_id: str,
        *,
        integrity: str | None = None,
        verification: str | None = None,
        reason: str = "",
    ) -> EvidenceRecord | None:
        repo = self._repo(SCHEMAS[0])
        row = repo.get(evidence_id)
        if row is None:
            return None
        changes: dict[str, Any] = {}
        if integrity is not None:
            changes["integrity_status"] = integrity
        if verification is not None:
            changes["verification_status"] = verification
        if changes:
            repo.update(evidence_id, changes)
            record = self._evidence_from_row(repo.get(evidence_id))
            self.add_revision(
                "evidence", evidence_id, record.version,
                record.content_digest,
                change_summary=reason or "status change",
                snapshot=dict(record.as_dict()))
            return record
        return self._evidence_from_row(row)

    # -- claims ------------------------------------------------------------
    def put_claim(self, claim: ClaimRecord, *, changed: bool) -> bool:
        """Persist a claim.  ``changed=True`` bumps version + history."""
        repo = self._repo(SCHEMAS[1])
        row = {
            "claim_id": claim.claim_id,
            "text": claim.text,
            "category": claim.category.value,
            "subject": claim.subject,
            "predicate": claim.predicate,
            "value": claim.value,
            "units": claim.units,
            "currency": claim.currency,
            "period_start": iso(claim.period_start),
            "period_end": iso(claim.period_end),
            "created_at": iso(claim.created_at),
            "evaluated_at": iso(claim.evaluated_at),
            "supporting_ids": _json(list(claim.supporting_ids)),
            "contradicting_ids": _json(list(claim.contradicting_ids)),
            "confidence": _json(dict(claim.confidence)) if claim.confidence
            else None,
            "verification_status": claim.verification_status.value,
            "dependencies": _json(list(claim.dependencies)),
            "derivation_method": claim.derivation_method.value,
            "version": claim.version,
            "history": _json([dict(h) for h in claim.history]),
            "extraction": _json(dict(claim.extraction)) if claim.extraction
            else None,
        }
        existing = repo.get(claim.claim_id)
        if existing is None:
            repo.insert(row)
            self.add_revision(
                "claim", claim.claim_id, claim.version,
                content_hash(row), change_summary="created",
                snapshot=dict(claim.as_dict()))
            return True
        if not changed:
            return False
        repo.update(claim.claim_id, row)
        self.add_revision(
            "claim", claim.claim_id, claim.version, content_hash(row),
            change_summary="updated", snapshot=dict(claim.as_dict()))
        return True

    def get_claim(self, claim_id: str) -> ClaimRecord | None:
        row = self._repo(SCHEMAS[1]).get(claim_id)
        return self._claim_from_row(row) if row else None

    @staticmethod
    def _claim_from_row(row: Mapping[str, Any]) -> ClaimRecord:
        data = dict(row)
        for key, default in (
            ("supporting_ids", []), ("contradicting_ids", []),
            ("dependencies", []), ("history", []),
        ):
            data[key] = _loads(row.get(key), default)
        data["confidence"] = _loads(row.get("confidence"), None)
        data["extraction"] = _loads(row.get("extraction"), None)
        return ClaimRecord.from_dict(data)

    def list_claims(
        self,
        *,
        subject: str | None = None,
        status: str | None = None,
        category: str | None = None,
        limit: int = _MAX_PAGE,
        offset: int = 0,
    ) -> list[ClaimRecord]:
        filters: list[FilterSpec] = []
        if subject:
            filters.append(FilterSpec("subject", FilterOp.EQ, subject))
        if status:
            filters.append(FilterSpec("verification_status", FilterOp.EQ,
                                      status))
        if category:
            filters.append(FilterSpec("category", FilterOp.EQ, category))
        rows = self._repo(SCHEMAS[1]).list(
            filters=tuple(filters),
            sorts=(SortSpec("created_at"), SortSpec("claim_id")),
            limit=max(1, min(int(limit), _MAX_PAGE)),
            offset=offset,
        )
        return [self._claim_from_row(r) for r in rows]

    # -- sources -----------------------------------------------------------
    def put_source(self, profile: SourceProfile) -> bool:
        repo = self._repo(SCHEMAS[2])
        row = {
            "source_id": profile.source_id,
            "source_type": profile.source_type,
            "organization": profile.organization,
            "official": (None if profile.official is None
                         else int(profile.official)),
            "is_primary": (None if profile.primary is None
                           else int(profile.primary)),
            "owner": profile.owner,
            "upstream_source_ids": _json(list(profile.upstream_source_ids)),
            "categories": _json(list(profile.categories)),
            "publication_behavior": profile.publication_behavior,
            "limitations": _json(list(profile.limitations)),
            "notes": _json(list(profile.notes)),
            "metadata_version": profile.metadata_version,
            "created_at": iso(profile.created_at),
            "updated_at": iso(profile.updated_at),
        }
        existing = repo.get(profile.source_id)
        if existing is None:
            repo.insert(row)
            return True
        repo.update(profile.source_id, row)
        return True

    def get_source(self, source_id: str) -> SourceProfile | None:
        row = self._repo(SCHEMAS[2]).get(source_id)
        if row is None:
            return None
        data = dict(row)
        for key in ("upstream_source_ids", "categories", "limitations",
                    "notes"):
            data[key] = _loads(row.get(key), [])
        if row.get("official") is not None:
            data["official"] = bool(row["official"])
        if row.get("is_primary") is not None:
            data["primary"] = bool(row["is_primary"])
        return SourceProfile.from_dict(data)

    def list_sources(self, *, limit: int = _MAX_PAGE) -> list[SourceProfile]:
        rows = self._repo(SCHEMAS[2]).list(
            sorts=(SortSpec("source_id"),),
            limit=max(1, min(int(limit), _MAX_PAGE)),
        )
        out = []
        for row in rows:
            data = dict(row)
            for key in ("upstream_source_ids", "categories", "limitations",
                        "notes"):
                data[key] = _loads(row.get(key), [])
            if row.get("official") is not None:
                data["official"] = bool(row["official"])
            if row.get("is_primary") is not None:
                data["primary"] = bool(row["is_primary"])
            out.append(SourceProfile.from_dict(data))
        return out

    # -- source deps / reliability / independence ---------------------------
    def add_source_dep(
        self, source_id: str, upstream_id: str, *, confidence: str,
        basis: str, observed_at: str,
    ) -> bool:
        dep_id = content_hash({"a": source_id, "b": upstream_id})
        repo = self._repo(SCHEMAS[3])
        if repo.get(dep_id) is not None:
            return False
        repo.insert({
            "dep_id": dep_id,
            "source_id": source_id,
            "upstream_id": upstream_id,
            "confidence": confidence,
            "basis": basis,
            "observed_at": observed_at,
        })
        return True

    def source_deps(self, source_id: str) -> list[dict[str, Any]]:
        return self._repo(SCHEMAS[3]).list(
            filters=(FilterSpec("source_id", FilterOp.EQ, source_id),),
            sorts=(SortSpec("upstream_id"),),
            limit=_MAX_PAGE,
        )

    def all_source_deps(self) -> list[dict[str, Any]]:
        return self._repo(SCHEMAS[3]).list(
            sorts=(SortSpec("source_id"), SortSpec("upstream_id")),
            limit=_MAX_PAGE,
        )

    def add_reliability_obs(
        self, source_id: str, dimension: str, *, value: str | None,
        kind: str, note: str, observed_at: str,
    ) -> str:
        obs_id = content_hash({
            "s": source_id, "d": dimension, "k": kind, "v": value,
            "n": note, "t": observed_at,
        })
        repo = self._repo(SCHEMAS[4])
        if repo.get(obs_id) is None:
            repo.insert({
                "obs_id": obs_id,
                "source_id": source_id,
                "dimension": dimension,
                "value": value,
                "kind": kind,
                "note": note,
                "observed_at": observed_at,
            })
        return obs_id

    def reliability_obs(
        self, source_id: str, dimension: str | None = None
    ) -> list[dict[str, Any]]:
        filters: list[FilterSpec] = [
            FilterSpec("source_id", FilterOp.EQ, source_id)]
        if dimension:
            filters.append(FilterSpec("dimension", FilterOp.EQ, dimension))
        return self._repo(SCHEMAS[4]).list(
            filters=tuple(filters),
            sorts=(SortSpec("observed_at"), SortSpec("obs_id")),
            limit=_MAX_PAGE,
        )

    def upsert_independence(
        self, source_a: str, source_b: str, *, state: str, basis: str,
        shared: list[str], observed_at: str,
    ) -> None:
        pair = sorted((source_a, source_b))
        pair_id = content_hash({"pair": pair})
        repo = self._repo(SCHEMAS[5])
        row = {
            "pair_id": pair_id,
            "source_a": pair[0],
            "source_b": pair[1],
            "state": state,
            "basis": basis,
            "shared": _json(shared),
            "observed_at": observed_at,
        }
        if repo.get(pair_id) is None:
            repo.insert(row)
        else:
            repo.update(pair_id, row)

    def independence_rows(
        self, source_id: str | None = None
    ) -> list[dict[str, Any]]:
        if source_id is None:
            rows = self._repo(SCHEMAS[5]).list(
                sorts=(SortSpec("pair_id"),), limit=_MAX_PAGE)
        else:
            rows = self._repo(SCHEMAS[5]).list(
                filters=(FilterSpec("source_a", FilterOp.EQ, source_id),),
                sorts=(SortSpec("pair_id"),), limit=_MAX_PAGE)
            rows += self._repo(SCHEMAS[5]).list(
                filters=(FilterSpec("source_b", FilterOp.EQ, source_id),),
                sorts=(SortSpec("pair_id"),), limit=_MAX_PAGE)
        out = []
        seen: set[str] = set()
        for r in rows:
            if r["pair_id"] in seen:
                continue
            seen.add(r["pair_id"])
            r = dict(r)
            r["shared"] = _loads(r.get("shared"), [])
            out.append(r)
        return out

    # -- edges -------------------------------------------------------------
    def add_edge(self, edge: EvidenceEdge) -> bool:
        repo = self._repo(SCHEMAS[6])
        if repo.get(edge.edge_id) is not None:
            return False
        # triple uniqueness: same (from, to, rel) is idempotent
        dupes = repo.list(
            filters=(
                FilterSpec("from_id", FilterOp.EQ, edge.from_id),
                FilterSpec("to_id", FilterOp.EQ, edge.to_id),
                FilterSpec("rel_type", FilterOp.EQ, edge.rel_type.value),
            ),
            limit=1,
        )
        if dupes:
            return False
        repo.insert({
            "edge_id": edge.edge_id,
            "from_id": edge.from_id,
            "to_id": edge.to_id,
            "rel_type": edge.rel_type.value,
            "metadata": _json(dict(edge.metadata)),
            "created_at": iso(edge.created_at),
        })
        return True

    def get_edge(self, edge_id: str) -> EvidenceEdge | None:
        row = self._repo(SCHEMAS[6]).get(edge_id)
        if row is None:
            return None
        data = dict(row)
        data["metadata"] = _loads(row.get("metadata"), {})
        return EvidenceEdge.from_dict(data)

    def edges_for(
        self, node_id: str, *, rel_type: str | None = None,
        outbound: bool = True, inbound: bool = True,
        limit: int = _MAX_PAGE,
    ) -> list[EvidenceEdge]:
        repo = self._repo(SCHEMAS[6])
        rows: list[dict[str, Any]] = []
        if outbound:
            fl = [FilterSpec("from_id", FilterOp.EQ, node_id)]
            if rel_type:
                fl.append(FilterSpec("rel_type", FilterOp.EQ, rel_type))
            rows += repo.list(filters=tuple(fl),
                              sorts=(SortSpec("to_id"), SortSpec("rel_type")),
                              limit=limit)
        if inbound:
            fl = [FilterSpec("to_id", FilterOp.EQ, node_id)]
            if rel_type:
                fl.append(FilterSpec("rel_type", FilterOp.EQ, rel_type))
            rows += repo.list(filters=tuple(fl),
                              sorts=(SortSpec("from_id"), SortSpec("rel_type")),
                              limit=limit)
        out: list[EvidenceEdge] = []
        seen: set[str] = set()
        for r in rows:
            if r["edge_id"] in seen:
                continue
            seen.add(r["edge_id"])
            data = dict(r)
            data["metadata"] = _loads(r.get("metadata"), {})
            out.append(EvidenceEdge.from_dict(data))
        out.sort(key=lambda e: (e.from_id, e.to_id, e.rel_type.value))
        return out[:limit]

    def all_edges(self, *, limit: int = _MAX_PAGE,
                  offset: int = 0) -> list[EvidenceEdge]:
        rows = self._repo(SCHEMAS[6]).list(
            sorts=(SortSpec("from_id"), SortSpec("to_id"),
                   SortSpec("rel_type")),
            limit=max(1, min(int(limit), _MAX_PAGE)),
            offset=offset,
        )
        out = []
        for r in rows:
            data = dict(r)
            data["metadata"] = _loads(r.get("metadata"), {})
            out.append(EvidenceEdge.from_dict(data))
        return out

    def count_edges(self) -> int:
        return self._repo(SCHEMAS[6]).count()

    # -- assessments -------------------------------------------------------
    def put_assessment(self, assessment: VerificationAssessment) -> bool:
        repo = self._repo(SCHEMAS[7])
        if repo.get(assessment.assessment_id) is not None:
            return False
        a = assessment
        repo.insert({
            "assessment_id": a.assessment_id,
            "claim_id": a.claim_id,
            "status": a.status.value,
            "as_of": iso(a.as_of),
            "assessed_at": iso(a.assessed_at),
            "policy_version": a.policy_version,
            "dimensions": _json(dict(a.dimensions)),
            "rules_applied": _json(list(a.rules_applied)),
            "considered_ids": _json(list(a.considered_ids)),
            "excluded": _json([dict(e) for e in a.excluded]),
            "uncertainty": _json(list(a.uncertainty)),
            "needed": _json(list(a.needed)),
            "independence": _json(dict(a.independence)),
            "conflicts": _json(list(a.conflicts)),
            "supporting_ids": _json(list(a.supporting_ids)),
            "contradicting_ids": _json(list(a.contradicting_ids)),
            "report": _json(dict(a.report)),
            "correlation_id": a.correlation_id,
        })
        return True

    @staticmethod
    def _assessment_from_row(row: Mapping[str, Any]) -> VerificationAssessment:
        data = dict(row)
        for key in ("dimensions", "rules_applied", "considered_ids",
                    "excluded", "uncertainty", "needed", "independence",
                    "conflicts", "supporting_ids", "contradicting_ids",
                    "report"):
            default: Any = {} if key in (
                "dimensions", "independence", "report") else []
            data[key] = _loads(row.get(key), default)
        return VerificationAssessment.from_dict(data)

    def get_assessment(
        self, assessment_id: str
    ) -> VerificationAssessment | None:
        row = self._repo(SCHEMAS[7]).get(assessment_id)
        return self._assessment_from_row(row) if row else None

    def assessments_for(
        self, claim_id: str, *, limit: int = 100
    ) -> list[VerificationAssessment]:
        rows = self._repo(SCHEMAS[7]).list(
            filters=(FilterSpec("claim_id", FilterOp.EQ, claim_id),),
            sorts=(SortSpec("assessed_at", descending=True),
                   SortSpec("assessment_id", descending=True)),
            limit=min(limit, _MAX_PAGE),
        )
        return [self._assessment_from_row(r) for r in rows]

    def latest_assessment(self, claim_id: str) -> VerificationAssessment | None:
        rows = self.assessments_for(claim_id, limit=1)
        return rows[0] if rows else None

    # -- conflicts ---------------------------------------------------------
    def put_conflict(self, conflict: ConflictRecord) -> bool:
        repo = self._repo(SCHEMAS[8])
        c = conflict
        row = {
            "conflict_id": c.conflict_id,
            "category": c.category.value,
            "severity": c.severity.value,
            "state": c.state.value,
            "subject": c.subject,
            "metric": c.metric,
            "period": c.period,
            "detected_at": iso(c.detected_at),
            "updated_at": iso(c.updated_at),
            "comparability": _json(dict(c.comparability)),
            "competing_evidence": _json(
                [dict(e) for e in c.competing_evidence]),
            "competing_claims": _json(list(c.competing_claims)),
            "resolution": _json(dict(c.resolution)) if c.resolution
            else None,
            "history": _json([dict(h) for h in c.history]),
        }
        existing = repo.get(c.conflict_id)
        if existing is None:
            repo.insert(row)
            return True
        repo.update(c.conflict_id, row)
        return True

    @staticmethod
    def _conflict_from_row(row: Mapping[str, Any]) -> ConflictRecord:
        data = dict(row)
        for key in ("comparability", "competing_evidence",
                    "competing_claims", "resolution", "history"):
            default: Any = {} if key == "comparability" else (
                None if key == "resolution" else [])
            data[key] = _loads(row.get(key), default)
        return ConflictRecord.from_dict(data)

    def get_conflict(self, conflict_id: str) -> ConflictRecord | None:
        row = self._repo(SCHEMAS[8]).get(conflict_id)
        return self._conflict_from_row(row) if row else None

    def list_conflicts(
        self, *, state: str | None = None, subject: str | None = None,
        limit: int = _MAX_PAGE, offset: int = 0,
    ) -> list[ConflictRecord]:
        filters: list[FilterSpec] = []
        if state:
            filters.append(FilterSpec("state", FilterOp.EQ, state))
        if subject:
            filters.append(FilterSpec("subject", FilterOp.EQ, subject))
        rows = self._repo(SCHEMAS[8]).list(
            filters=tuple(filters),
            sorts=(SortSpec("detected_at", descending=True),
                   SortSpec("conflict_id")),
            limit=max(1, min(int(limit), _MAX_PAGE)),
            offset=offset,
        )
        return [self._conflict_from_row(r) for r in rows]

    # -- revisions / snapshots / policies ----------------------------------
    def add_revision(
        self, entity_type: str, entity_id: str, version: int,
        payload_hash: str, *, change_summary: str,
        snapshot: Mapping[str, Any],
    ) -> str:
        revision_id = content_hash({
            "t": entity_type, "i": entity_id, "v": version,
            "h": payload_hash, "s": change_summary,
        })
        repo = self._repo(SCHEMAS[9])
        if repo.get(revision_id) is None:
            repo.insert({
                "revision_id": revision_id,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "version": version,
                "payload_hash": payload_hash,
                "change_summary": change_summary,
                "snapshot": _json(dict(snapshot)),
                "created_at": utcnow_iso(),
            })
        return revision_id

    def revisions(
        self, entity_type: str, entity_id: str, *, limit: int = 100
    ) -> list[dict[str, Any]]:
        rows = self._repo(SCHEMAS[9]).list(
            filters=(
                FilterSpec("entity_type", FilterOp.EQ, entity_type),
                FilterSpec("entity_id", FilterOp.EQ, entity_id),
            ),
            sorts=(SortSpec("version"),),
            limit=min(limit, _MAX_PAGE),
        )
        out = []
        for r in rows:
            data = dict(r)
            data["snapshot"] = _loads(r.get("snapshot"), {})
            out.append(data)
        return out

    def put_snapshot(
        self, subject: str, as_of: str, mode: str,
        evidence_ids: list[str], digest: str,
    ) -> str:
        snapshot_id = content_hash(
            {"s": subject, "a": as_of, "m": mode, "e": evidence_ids})
        repo = self._repo(SCHEMAS[10])
        if repo.get(snapshot_id) is None:
            repo.insert({
                "snapshot_id": snapshot_id,
                "subject": subject,
                "as_of": as_of,
                "mode": mode,
                "evidence_ids": _json(evidence_ids),
                "digest": digest,
                "created_at": utcnow_iso(),
            })
        return snapshot_id

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        row = self._repo(SCHEMAS[10]).get(snapshot_id)
        if row is None:
            return None
        data = dict(row)
        data["evidence_ids"] = _loads(row.get("evidence_ids"), [])
        return data

    def put_policy(self, kind: str, version: str,
                   definition: Mapping[str, Any]) -> str:
        policy_id = f"{kind}@{version}"
        repo = self._repo(SCHEMAS[11])
        row = {
            "policy_id": policy_id,
            "kind": kind,
            "version": version,
            "definition": _json(dict(definition)),
            "created_at": utcnow_iso(),
        }
        existing = repo.get(policy_id)
        if existing is None:
            repo.insert(row)
        return policy_id

    def get_policy(self, kind: str, version: str) -> dict[str, Any] | None:
        row = self._repo(SCHEMAS[11]).get(f"{kind}@{version}")
        if row is None:
            return None
        data = dict(row)
        data["definition"] = _loads(row.get("definition"), {})
        return data

    def list_policies(self, kind: str | None = None) -> list[dict[str, Any]]:
        filters = () if kind is None else (
            FilterSpec("kind", FilterOp.EQ, kind),)
        rows = self._repo(SCHEMAS[11]).list(
            filters=filters,
            sorts=(SortSpec("kind"), SortSpec("version")),
            limit=_MAX_PAGE,
        )
        out = []
        for r in rows:
            data = dict(r)
            data["definition"] = _loads(r.get("definition"), {})
            out.append(data)
        return out
