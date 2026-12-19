"""Memory persistence: 20 logical schemas over ``omar_data`` plus an
FTS5 search index with a plain-table fallback.

Conventions (shared with Phase 1.3–1.5):

* ``RepositoryFactory.create(schema, namespace=…)`` owns DDL — no
  second database engine;
* ISO-8601 ``+00:00`` string timestamps (lexicographic time filters);
* stable content-derived ids; ``version`` columns for optimistic
  concurrency; append-only ``memory_revisions`` for history;
* FTS5 is created through the shared ``data.database`` engine when
  available — if SQLite lacks FTS5 the store degrades to LIKE-based
  lexical search over ``memory_search_docs`` and reports honestly.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterable, Mapping, Sequence

from omar_data.schema import DDL
from omar_data.types import ColumnDef, FilterSpec, IndexDef, TableSchema

from .errors import MemoryDependencyError, RetrievalLimitError
from .models import (
    EntityAlias,
    EntityMerge,
    ExternalIdentifier,
    KnowledgeAnalysis,
    KnowledgeCollection,
    KnowledgeEntity,
    KnowledgeEvent,
    KnowledgeFact,
    KnowledgeObservation,
    KnowledgeRelationship,
    KnowledgeRevision,
    KnowledgeSnapshot,
    TaskContext,
    content_hash,
    utcnow_iso,
)
from .types import (
    AnalysisType,
    EntityType,
    EventCategory,
    FactDataType,
    IdentityState,
    KnowledgeStatus,
    ObservationKind,
    ReviewState,
    normalize_verification_state,
)

MAX_PAGE = 500

# ---------------------------------------------------------------------------
# schema definitions
# ---------------------------------------------------------------------------


def _t(name: str, *cols: ColumnDef,
       indexes: Sequence[IndexDef] = ()) -> TableSchema:
    return TableSchema(
        name=name,
        columns=(ColumnDef("namespace", "TEXT", nullable=False), *cols),
        indexes=tuple(indexes),
    )


SCHEMAS: tuple[TableSchema, ...] = (
    _t("memory_entities",
       ColumnDef("entity_id", "TEXT", primary_key=True),
       ColumnDef("entity_type", "TEXT", nullable=False),
       ColumnDef("canonical_name", "TEXT", nullable=False),
       ColumnDef("norm_name", "TEXT", nullable=False),
       ColumnDef("country", "TEXT"),
       ColumnDef("jurisdiction", "TEXT"),
       ColumnDef("identity_state", "TEXT", nullable=False),
       ColumnDef("identity_confidence", "REAL"),
       ColumnDef("aliases_json", "TEXT", nullable=False, default="[]"),
       ColumnDef("identifiers_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("related_ids_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("source_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("evidence_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("metadata_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("content_digest", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(
           IndexDef(("entity_type",)),
           IndexDef(("norm_name",)),
           IndexDef(("country",)),
           IndexDef(("updated_at",)),
       )),
    _t("memory_entity_aliases",
       ColumnDef("alias_id", "TEXT", primary_key=True),
       ColumnDef("entity_id", "TEXT", nullable=False),
       ColumnDef("alias", "TEXT", nullable=False),
       ColumnDef("norm_alias", "TEXT", nullable=False),
       ColumnDef("alias_type", "TEXT", nullable=False),
       ColumnDef("source_ref", "TEXT"),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("entity_id",)), IndexDef(("norm_alias",)))),
    _t("memory_entity_ids",
       ColumnDef("ext_id", "TEXT", primary_key=True),
       ColumnDef("entity_id", "TEXT", nullable=False),
       ColumnDef("id_type", "TEXT", nullable=False),
       ColumnDef("id_value", "TEXT", nullable=False),
       ColumnDef("exchange", "TEXT"),
       ColumnDef("verified", "INTEGER", nullable=False, default=0),
       ColumnDef("source_ref", "TEXT"),
       indexes=(IndexDef(("id_type", "id_value")),
                IndexDef(("entity_id",)))),
    _t("memory_entity_merges",
       ColumnDef("merge_id", "TEXT", primary_key=True),
       ColumnDef("winner_id", "TEXT", nullable=False),
       ColumnDef("loser_id", "TEXT", nullable=False),
       ColumnDef("method", "TEXT", nullable=False),
       ColumnDef("confidence", "REAL"),
       ColumnDef("state", "TEXT", nullable=False),
       ColumnDef("reason", "TEXT", nullable=False),
       ColumnDef("evidence_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("decided_at", "TEXT"),
       ColumnDef("actor", "TEXT", nullable=False),
       ColumnDef("history_json", "TEXT", nullable=False, default="[]"),
       indexes=(IndexDef(("winner_id",)), IndexDef(("loser_id",)),
                IndexDef(("state",)))),
    _t("memory_facts",
       ColumnDef("fact_id", "TEXT", primary_key=True),
       ColumnDef("subject_id", "TEXT", nullable=False),
       ColumnDef("predicate", "TEXT", nullable=False),
       ColumnDef("object_value", "TEXT"),
       ColumnDef("data_type", "TEXT", nullable=False),
       ColumnDef("units", "TEXT"),
       ColumnDef("currency", "TEXT"),
       ColumnDef("valid_from", "TEXT"),
       ColumnDef("valid_to", "TEXT"),
       ColumnDef("recorded_at", "TEXT", nullable=False),
       ColumnDef("source_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("evidence_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("claim_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("verification_state", "TEXT", nullable=False),
       ColumnDef("assessment_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("superseded_by", "TEXT"),
       ColumnDef("supersession_reason", "TEXT"),
       ColumnDef("review_state", "TEXT", nullable=False),
       ColumnDef("derivation_json", "TEXT"),
       ColumnDef("metadata_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("content_digest", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(
           IndexDef(("subject_id",)),
           IndexDef(("predicate",)),
           IndexDef(("verification_state",)),
           IndexDef(("status",)),
           IndexDef(("valid_from",)),
           IndexDef(("recorded_at",)),
       )),
    _t("memory_relationships",
       ColumnDef("rel_id", "TEXT", primary_key=True),
       ColumnDef("from_id", "TEXT", nullable=False),
       ColumnDef("to_id", "TEXT", nullable=False),
       ColumnDef("rel_type", "TEXT", nullable=False),
       ColumnDef("valid_from", "TEXT"),
       ColumnDef("valid_to", "TEXT"),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("evidence_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("source_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("properties_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("content_digest", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("from_id",)), IndexDef(("to_id",)),
                IndexDef(("rel_type",)), IndexDef(("status",)))),
    _t("memory_events",
       ColumnDef("event_id", "TEXT", primary_key=True),
       ColumnDef("event_type", "TEXT", nullable=False),
       ColumnDef("title", "TEXT", nullable=False),
       ColumnDef("occurred_at", "TEXT", nullable=False),
       ColumnDef("published_at", "TEXT"),
       ColumnDef("recorded_at", "TEXT", nullable=False),
       ColumnDef("dedup_key", "TEXT", nullable=False),
       ColumnDef("entity_ids_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("instrument_ids_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("evidence_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("source_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("revision_of", "TEXT"),
       ColumnDef("payload_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("content_digest", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(
           IndexDef(("event_type",)),
           IndexDef(("occurred_at",)),
           IndexDef(("dedup_key",)),
       )),
    _t("memory_analyses",
       ColumnDef("analysis_id", "TEXT", primary_key=True),
       ColumnDef("analysis_type", "TEXT", nullable=False),
       ColumnDef("title", "TEXT", nullable=False),
       ColumnDef("subject_ids_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("input_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("evidence_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("claim_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("methodology_version", "TEXT", nullable=False),
       ColumnDef("assumptions_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("evaluated_at", "TEXT", nullable=False),
       ColumnDef("model_info_json", "TEXT"),
       ColumnDef("outputs_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("limitations", "TEXT"),
       ColumnDef("verification_state", "TEXT", nullable=False),
       ColumnDef("reproducibility_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("analysis_type",)),
                IndexDef(("evaluated_at",)))),
    _t("memory_observations",
       ColumnDef("observation_id", "TEXT", primary_key=True),
       ColumnDef("kind", "TEXT", nullable=False),
       ColumnDef("subject", "TEXT", nullable=False),
       ColumnDef("metric", "TEXT", nullable=False),
       ColumnDef("value", "TEXT"),
       ColumnDef("observed_at", "TEXT", nullable=False),
       ColumnDef("valid_at", "TEXT"),
       ColumnDef("evidence_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("metadata_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("content_digest", "TEXT", nullable=False),
       indexes=(IndexDef(("kind",)), IndexDef(("subject",)),
                IndexDef(("observed_at",)))),
    _t("memory_revisions",
       ColumnDef("revision_id", "TEXT", primary_key=True),
       ColumnDef("object_type", "TEXT", nullable=False),
       ColumnDef("object_id", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False),
       ColumnDef("change_kind", "TEXT", nullable=False),
       ColumnDef("snapshot_json", "TEXT", nullable=False),
       ColumnDef("changed_fields_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("changed_at", "TEXT", nullable=False),
       ColumnDef("actor", "TEXT", nullable=False),
       ColumnDef("note", "TEXT"),
       indexes=(IndexDef(("object_type", "object_id")),)),
    _t("memory_snapshots",
       ColumnDef("snapshot_id", "TEXT", primary_key=True),
       ColumnDef("scope", "TEXT", nullable=False),
       ColumnDef("subject", "TEXT"),
       ColumnDef("as_of", "TEXT", nullable=False),
       ColumnDef("mode", "TEXT", nullable=False),
       ColumnDef("digest", "TEXT", nullable=False),
       ColumnDef("rows_json", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("subject",)), IndexDef(("as_of",)))),
    _t("memory_collections",
       ColumnDef("collection_id", "TEXT", primary_key=True),
       ColumnDef("name", "TEXT", nullable=False),
       ColumnDef("description", "TEXT", nullable=False, default=""),
       ColumnDef("tags_json", "TEXT", nullable=False, default="[]"),
       ColumnDef("access_policy_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("content_digest", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1)),
    _t("memory_collection_members",
       ColumnDef("member_id", "TEXT", primary_key=True),
       ColumnDef("collection_id", "TEXT", nullable=False),
       ColumnDef("object_type", "TEXT", nullable=False),
       ColumnDef("object_id", "TEXT", nullable=False),
       ColumnDef("added_at", "TEXT", nullable=False),
       ColumnDef("added_by", "TEXT", nullable=False),
       indexes=(IndexDef(("collection_id",), unique=False),
                IndexDef(("object_type", "object_id")))),
    _t("memory_policies",
       ColumnDef("policy_id", "TEXT", primary_key=True),
       ColumnDef("kind", "TEXT", nullable=False),
       ColumnDef("version", "TEXT", nullable=False),
       ColumnDef("definition_json", "TEXT", nullable=False),
       ColumnDef("active", "INTEGER", nullable=False, default=1),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("kind",)),)),
    _t("memory_ingestion",
       ColumnDef("batch_id", "TEXT", primary_key=True),
       ColumnDef("input_type", "TEXT", nullable=False),
       ColumnDef("source", "TEXT"),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("accepted", "INTEGER", nullable=False, default=0),
       ColumnDef("rejected", "INTEGER", nullable=False, default=0),
       ColumnDef("duplicates", "INTEGER", nullable=False, default=0),
       ColumnDef("ambiguous", "INTEGER", nullable=False, default=0),
       ColumnDef("started_at", "TEXT", nullable=False),
       ColumnDef("finished_at", "TEXT"),
       ColumnDef("report_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("correlation_id", "TEXT"),
       indexes=(IndexDef(("status",)), IndexDef(("started_at",)))),
    _t("memory_ingestion_items",
       ColumnDef("item_id", "TEXT", primary_key=True),
       ColumnDef("batch_id", "TEXT", nullable=False),
       ColumnDef("seq", "INTEGER", nullable=False),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("object_type", "TEXT"),
       ColumnDef("object_id", "TEXT"),
       ColumnDef("reason", "TEXT"),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("batch_id",)), IndexDef(("status",)))),
    _t("memory_task_context",
       ColumnDef("task_id", "TEXT", primary_key=True),
       ColumnDef("workspace", "TEXT", nullable=False),
       ColumnDef("objective", "TEXT", nullable=False),
       ColumnDef("entity_ids_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("preferences_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("intermediate_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("state", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       ColumnDef("expires_at", "TEXT"),
       indexes=(IndexDef(("workspace",)), IndexDef(("state",)))),
    _t("memory_cleanup_runs",
       ColumnDef("run_id", "TEXT", primary_key=True),
       ColumnDef("mode", "TEXT", nullable=False),
       ColumnDef("retention_class", "TEXT", nullable=False),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("eligible", "INTEGER", nullable=False, default=0),
       ColumnDef("affected", "INTEGER", nullable=False, default=0),
       ColumnDef("started_at", "TEXT", nullable=False),
       ColumnDef("finished_at", "TEXT"),
       ColumnDef("report_json", "TEXT", nullable=False, default="{}"),
       indexes=(IndexDef(("mode",)),)),
    _t("memory_search_docs",
       ColumnDef("doc_id", "TEXT", primary_key=True),
       ColumnDef("object_type", "TEXT", nullable=False),
       ColumnDef("object_id", "TEXT", nullable=False),
       ColumnDef("title", "TEXT", nullable=False),
       ColumnDef("body", "TEXT", nullable=False, default=""),
       ColumnDef("updated_at", "TEXT", nullable=False),
       indexes=(IndexDef(("object_type",)), IndexDef(("object_id",)))),
    _t("memory_edges",
       ColumnDef("edge_id", "TEXT", primary_key=True),
       ColumnDef("from_id", "TEXT", nullable=False),
       ColumnDef("to_id", "TEXT", nullable=False),
       ColumnDef("rel_type", "TEXT", nullable=False),
       ColumnDef("valid_from", "TEXT"),
       ColumnDef("valid_to", "TEXT"),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("evidence_refs_json", "TEXT", nullable=False,
                 default="[]"),
       ColumnDef("properties_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("content_digest", "TEXT", nullable=False),
       ColumnDef("created_at", "TEXT", nullable=False),
       indexes=(IndexDef(("from_id",)), IndexDef(("to_id",)),
                IndexDef(("rel_type",)),
                IndexDef(("from_id", "to_id", "rel_type"),
                         unique=True))),
)

_FTS_RE = re.compile(r"[^\w\s]")


def _fts_quote(term: str) -> str:
    """Safely quote one user term for an FTS5 MATCH expression."""
    cleaned = _FTS_RE.sub(" ", str(term))
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        return '""'
    if any(ch in cleaned for ch in '"*'):
        cleaned = cleaned.replace('"', '""')
    return f'"{cleaned}"'


def build_match_query(query: str, *, prefix: bool = True) -> str:
    """Build a safe FTS5 MATCH string: quoted terms, optional prefix
    star on the final term. Never passes raw user input through."""
    terms = [t for t in re.split(r"\s+", str(query).strip()) if t]
    if not terms:
        raise ValueError("empty search query")
    if len(terms) > 12:
        raise RetrievalLimitError(
            "search query has too many terms", context={"terms": len(terms)})
    quoted = [_fts_quote(t) for t in terms]
    if prefix and not quoted[-1].endswith('""'):
        quoted[-1] = quoted[-1][:-1] + '*"' if quoted[-1].endswith('"') \
            else quoted[-1] + "*"
    return " ".join(quoted)


def _loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# row ↔ model conversion
# ---------------------------------------------------------------------------

def _entity_from_row(row: Mapping[str, Any]) -> KnowledgeEntity:
    aliases = tuple(
        EntityAlias(**a) for a in _loads(row.get("aliases_json"), []))
    identifiers = tuple(
        ExternalIdentifier(**i)
        for i in _loads(row.get("identifiers_json"), []))
    from .models import KnowledgeEvidenceRef, KnowledgeSourceRef
    sources = tuple(KnowledgeSourceRef(**s)
                    for s in _loads(row.get("source_refs_json"), []))
    evidences = tuple(KnowledgeEvidenceRef(**e)
                      for e in _loads(row.get("evidence_refs_json"), []))
    return KnowledgeEntity(
        entity_id=row["entity_id"],
        entity_type=EntityType.coerce(row["entity_type"]),
        canonical_name=row["canonical_name"],
        norm_name=row["norm_name"],
        country=row.get("country"),
        jurisdiction=row.get("jurisdiction"),
        identity_state=IdentityState.coerce(row["identity_state"]),
        identity_confidence=row.get("identity_confidence"),
        aliases=aliases, identifiers=identifiers,
        related_ids=tuple(_loads(row.get("related_ids_json"), [])),
        source_refs=sources, evidence_refs=evidences,
        created_at=row["created_at"], updated_at=row["updated_at"],
        version=int(row.get("version", 1)),
        metadata=_loads(row.get("metadata_json"), {}),
    )


def _fact_from_row(row: Mapping[str, Any]) -> KnowledgeFact:
    from .models import (
        KnowledgeAssessment,
        KnowledgeDerivation,
        KnowledgeEvidenceRef,
        KnowledgeSourceRef,
    )
    deriv_raw = _loads(row.get("derivation_json"), None)
    return KnowledgeFact(
        fact_id=row["fact_id"],
        subject_id=row["subject_id"],
        predicate=row["predicate"],
        object_value=row.get("object_value"),
        data_type=FactDataType.coerce(row["data_type"]),
        units=row.get("units"),
        currency=row.get("currency"),
        valid_from=row.get("valid_from"),
        valid_to=row.get("valid_to"),
        recorded_at=row["recorded_at"],
        source_refs=tuple(KnowledgeSourceRef(**s) for s in
                          _loads(row.get("source_refs_json"), [])),
        evidence_refs=tuple(KnowledgeEvidenceRef(**e) for e in
                            _loads(row.get("evidence_refs_json"), [])),
        claim_refs=tuple(_loads(row.get("claim_refs_json"), [])),
        verification_state=row["verification_state"],
        assessment=KnowledgeAssessment(
            **_loads(row.get("assessment_json"), {})),
        status=KnowledgeStatus.coerce(row["status"]),
        version=int(row.get("version", 1)),
        superseded_by=row.get("superseded_by"),
        supersession_reason=row.get("supersession_reason"),
        review_state=ReviewState.coerce(row["review_state"]),
        derivation=(KnowledgeDerivation(**deriv_raw)
                    if deriv_raw else None),
        metadata=_loads(row.get("metadata_json"), {}),
    )


def _rel_from_row(row: Mapping[str, Any]) -> KnowledgeRelationship:
    from .models import KnowledgeEvidenceRef, KnowledgeSourceRef
    return KnowledgeRelationship(
        rel_id=row["rel_id"], from_id=row["from_id"], to_id=row["to_id"],
        rel_type=row["rel_type"],
        valid_from=row.get("valid_from"), valid_to=row.get("valid_to"),
        status=KnowledgeStatus.coerce(row["status"]),
        evidence_refs=tuple(KnowledgeEvidenceRef(**e) for e in
                            _loads(row.get("evidence_refs_json"), [])),
        source_refs=tuple(KnowledgeSourceRef(**s) for s in
                          _loads(row.get("source_refs_json"), [])),
        properties=_loads(row.get("properties_json"), {}),
        created_at=row["created_at"], updated_at=row["updated_at"],
        version=int(row.get("version", 1)),
    )


def _event_from_row(row: Mapping[str, Any]) -> KnowledgeEvent:
    from .models import KnowledgeEvidenceRef, KnowledgeSourceRef
    return KnowledgeEvent(
        event_id=row["event_id"],
        event_type=EventCategory.coerce(row["event_type"]),
        title=row["title"], occurred_at=row["occurred_at"],
        published_at=row.get("published_at"),
        recorded_at=row["recorded_at"], dedup_key=row["dedup_key"],
        entity_ids=tuple(_loads(row.get("entity_ids_json"), [])),
        instrument_ids=tuple(_loads(row.get("instrument_ids_json"), [])),
        evidence_refs=tuple(KnowledgeEvidenceRef(**e) for e in
                            _loads(row.get("evidence_refs_json"), [])),
        source_refs=tuple(KnowledgeSourceRef(**s) for s in
                          _loads(row.get("source_refs_json"), [])),
        status=KnowledgeStatus.coerce(row["status"]),
        revision_of=row.get("revision_of"),
        payload=_loads(row.get("payload_json"), {}),
        version=int(row.get("version", 1)),
    )


def _analysis_from_row(row: Mapping[str, Any]) -> KnowledgeAnalysis:
    from .models import KnowledgeEvidenceRef
    return KnowledgeAnalysis(
        analysis_id=row["analysis_id"],
        analysis_type=AnalysisType.coerce(row["analysis_type"]),
        title=row["title"],
        subject_ids=tuple(_loads(row.get("subject_ids_json"), [])),
        input_refs=tuple(_loads(row.get("input_refs_json"), [])),
        evidence_refs=tuple(KnowledgeEvidenceRef(**e) for e in
                            _loads(row.get("evidence_refs_json"), [])),
        claim_refs=tuple(_loads(row.get("claim_refs_json"), [])),
        methodology_version=row["methodology_version"],
        assumptions=tuple(_loads(row.get("assumptions_json"), [])),
        evaluated_at=row["evaluated_at"],
        model_info=_loads(row.get("model_info_json"), None),
        outputs=_loads(row.get("outputs_json"), {}),
        limitations=row.get("limitations"),
        verification_state=row["verification_state"],
        reproducibility=_loads(row.get("reproducibility_json"), {}),
        status=KnowledgeStatus.coerce(row["status"]),
        version=int(row.get("version", 1)),
        created_at=row["created_at"],
    )


def _obs_from_row(row: Mapping[str, Any]) -> KnowledgeObservation:
    from .models import KnowledgeEvidenceRef
    return KnowledgeObservation(
        observation_id=row["observation_id"],
        kind=ObservationKind.coerce(row["kind"]),
        subject=row["subject"], metric=row["metric"],
        value=row.get("value"), observed_at=row["observed_at"],
        valid_at=row.get("valid_at"),
        evidence_refs=tuple(KnowledgeEvidenceRef(**e) for e in
                            _loads(row.get("evidence_refs_json"), [])),
        metadata=_loads(row.get("metadata_json"), {}),
    )


# ---------------------------------------------------------------------------
# MemoryStore
# ---------------------------------------------------------------------------


class MemoryStore:
    """Typed persistence facade over ``omar_data`` repositories.

    All writes are idempotent where identity is content-derived:
    inserting the same object twice returns ``created=False`` without
    duplicating rows or search documents.
    """

    def __init__(
        self,
        repositories: Any,
        *,
        namespace: str = "memory",
        engine: Any | None = None,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        if repositories is None:
            raise MemoryDependencyError(
                "data.repository unavailable — register "
                "DataInfrastructureModule before MemoryKnowledgeModule")
        self._factory = repositories
        self._namespace = namespace
        self._engine = engine
        self._emit_fn = emit
        self._repos: dict[str, Any] = {}
        self._fts_ready = False
        self._fts_supported: bool | None = None

    # -- schema lifecycle -------------------------------------------------
    def ensure_schemas(self) -> list[str]:
        created: list[str] = []
        for schema in SCHEMAS:
            if schema.name not in self._repos:
                self._repos[schema.name] = self._factory.create(
                    schema, namespace=self._namespace)
                created.append(schema.name)
        self._ensure_fts()
        return created

    def _repo(self, table: str) -> Any:
        if table not in self._repos:
            schema = next(s for s in SCHEMAS if s.name == table)
            self._repos[table] = self._factory.create(
                schema, namespace=self._namespace)
        return self._repos[table]

    @property
    def namespace(self) -> str:
        return self._namespace

    @property
    def engine(self) -> Any:
        return self._engine

    # -- FTS5 -------------------------------------------------------------
    def _ensure_fts(self) -> bool:
        """Create the FTS5 index when the engine supports it.

        Honest degradation: on failure ``fts_supported`` becomes
        ``False`` and lexical search uses the LIKE fallback.
        """
        if self._fts_ready:
            return bool(self._fts_supported)
        if self._engine is None:
            self._fts_supported = False
            self._fts_ready = True
            return False
        try:
            self._engine.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts "
                "USING fts5(object_type UNINDEXED, object_id UNINDEXED, "
                "text, tokenize='porter unicode61')")
            self._fts_supported = True
        except Exception:  # noqa: BLE001 — FTS5 may be compiled out
            self._fts_supported = False
        self._fts_ready = True
        return bool(self._fts_supported)

    @property
    def fts_supported(self) -> bool:
        return self._ensure_fts()

    def _fts_exec(self, sql: str, params: Sequence[Any]) -> None:
        if not self.fts_supported:
            return
        try:
            self._engine.execute(sql, params)
        except Exception:  # noqa: BLE001 — index sync never breaks writes
            pass

    # -- generic helpers --------------------------------------------------
    @staticmethod
    def _j(value: Any) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"),
                          default=str, ensure_ascii=True)

    def _upsert(self, table: str, pk: str, data: Mapping[str, Any]
                ) -> tuple[dict[str, Any], bool]:
        repo = self._repo(table)
        existing = repo.get(data[pk])
        if existing is None:
            return repo.insert(dict(data)), True
        # idempotent identical write
        compare = {k: v for k, v in data.items()
                   if k in existing and k != "version"}
        same = all(existing.get(k) == v for k, v in compare.items())
        if same and int(existing.get("version", 1)) == int(
                data.get("version", 1)):
            return existing, False
        return repo.update(data[pk], dict(data)), False

    # -- entities ---------------------------------------------------------
    def put_entity(self, entity: KnowledgeEntity
                   ) -> tuple[KnowledgeEntity, bool]:
        data = {
            "entity_id": entity.entity_id,
            "entity_type": entity.entity_type.value,
            "canonical_name": entity.canonical_name,
            "norm_name": entity.norm_name,
            "country": entity.country,
            "jurisdiction": entity.jurisdiction,
            "identity_state": entity.identity_state.value,
            "identity_confidence": entity.identity_confidence,
            "aliases_json": self._j([a.as_dict() for a in entity.aliases]),
            "identifiers_json": self._j(
                [i.as_dict() for i in entity.identifiers]),
            "related_ids_json": self._j(list(entity.related_ids)),
            "source_refs_json": self._j(
                [s.as_dict() for s in entity.source_refs]),
            "evidence_refs_json": self._j(
                [e.as_dict() for e in entity.evidence_refs]),
            "metadata_json": self._j(dict(entity.metadata)),
            "content_digest": entity.content_digest,
            "created_at": entity.created_at,
            "updated_at": entity.updated_at,
            "version": entity.version,
            "namespace": self._namespace,
        }
        row, created = self._upsert("memory_entities", "entity_id", data)
        # normalized alias rows (search accelerators)
        for alias in entity.aliases:
            aid = content_hash({"e": entity.entity_id,
                                "a": alias.alias.lower()})[:32]
            self._upsert("memory_entity_aliases", "alias_id", {
                "alias_id": f"al-{aid}", "entity_id": entity.entity_id,
                "alias": alias.alias,
                "norm_alias": alias.alias.lower(),
                "alias_type": alias.alias_type,
                "source_ref": alias.source_ref,
                "created_at": alias.created_at,
                "namespace": self._namespace,
            })
        for ident in entity.identifiers:
            self._upsert("memory_entity_ids", "ext_id", {
                "ext_id": f"xin-{content_hash({'k': ident.key(), 'e': entity.entity_id})[:32]}",
                "entity_id": entity.entity_id,
                "id_type": ident.id_type.lower(),
                "id_value": ident.id_value,
                "exchange": ident.exchange,
                "verified": 1 if ident.verified else 0,
                "source_ref": ident.source_ref,
                "namespace": self._namespace,
            })
        if created:
            self.index_document("entity", entity.entity_id,
                                entity.canonical_name,
                                " ".join(a.alias for a in entity.aliases))
        else:
            self.index_document("entity", entity.entity_id,
                                entity.canonical_name,
                                " ".join(a.alias for a in entity.aliases))
        return _entity_from_row(row), created

    def get_entity(self, entity_id: str) -> KnowledgeEntity | None:
        row = self._repo("memory_entities").get(entity_id)
        return _entity_from_row(row) if row else None

    def list_entities(
        self, *, entity_type: str | None = None,
        country: str | None = None, norm_name: str | None = None,
        identity_state: str | None = None, limit: int = MAX_PAGE,
        offset: int = 0,
    ) -> list[KnowledgeEntity]:
        filters = []
        if entity_type:
            filters.append(FilterSpec("entity_type", "eq", entity_type))
        if country:
            filters.append(FilterSpec("country", "eq", country))
        if norm_name:
            filters.append(FilterSpec("norm_name", "eq", norm_name))
        if identity_state:
            filters.append(
                FilterSpec("identity_state", "eq", identity_state))
        rows = self._repo("memory_entities").list(
            filters=filters, limit=min(int(limit), MAX_PAGE),
            offset=int(offset))
        return [_entity_from_row(r) for r in rows]

    def find_entities_by_alias(self, norm_alias: str
                               ) -> list[KnowledgeEntity]:
        rows = self._repo("memory_entity_aliases").list(
            filters=[FilterSpec("norm_alias", "eq", norm_alias)],
            limit=50)
        out: list[KnowledgeEntity] = []
        seen: set[str] = set()
        for r in rows:
            if r["entity_id"] in seen:
                continue
            seen.add(r["entity_id"])
            ent = self.get_entity(r["entity_id"])
            if ent:
                out.append(ent)
        return out

    def find_entities_by_identifier(self, id_type: str, id_value: str,
                                    exchange: str | None = None
                                    ) -> list[KnowledgeEntity]:
        filters = [
            FilterSpec("id_type", "eq", id_type.lower()),
            FilterSpec("id_value", "eq", id_value),
        ]
        rows = self._repo("memory_entity_ids").list(
            filters=filters, limit=50)
        out: list[KnowledgeEntity] = []
        for r in rows:
            if exchange and r.get("exchange") \
                    and r["exchange"] != exchange:
                continue
            ent = self.get_entity(r["entity_id"])
            if ent and ent not in out:
                out.append(ent)
        return out

    # -- merges -----------------------------------------------------------
    def put_merge(self, merge: EntityMerge) -> tuple[EntityMerge, bool]:
        row, created = self._upsert("memory_entity_merges", "merge_id", {
            "merge_id": merge.merge_id, "winner_id": merge.winner_id,
            "loser_id": merge.loser_id, "method": merge.method,
            "confidence": merge.confidence, "state": merge.state,
            "reason": merge.reason,
            "evidence_refs_json": self._j(
                [e.as_dict() for e in merge.evidence_refs]),
            "created_at": merge.created_at,
            "decided_at": merge.decided_at, "actor": merge.actor,
            "history_json": self._j([dict(h) for h in merge.history]),
            "namespace": self._namespace,
        })
        if created:
            from .models import EntityMerge as _EM  # noqa: F401
        return merge, created

    def get_merge(self, merge_id: str) -> EntityMerge | None:
        row = self._repo("memory_entity_merges").get(merge_id)
        if not row:
            return None
        from .models import KnowledgeEvidenceRef
        return EntityMerge(
            merge_id=row["merge_id"], winner_id=row["winner_id"],
            loser_id=row["loser_id"], method=row["method"],
            confidence=row.get("confidence"), state=row["state"],
            reason=row["reason"],
            evidence_refs=tuple(KnowledgeEvidenceRef(**e) for e in
                                _loads(row.get("evidence_refs_json"), [])),
            created_at=row["created_at"], decided_at=row.get("decided_at"),
            actor=row["actor"],
            history=tuple(_loads(row.get("history_json"), [])),
        )

    def list_merges(self, *, entity_id: str | None = None,
                    state: str | None = None,
                    limit: int = MAX_PAGE) -> list[EntityMerge]:
        filters = []
        if entity_id:
            filters.append(FilterSpec("winner_id", "eq", entity_id))
        if state:
            filters.append(FilterSpec("state", "eq", state))
        rows = self._repo("memory_entity_merges").list(
            filters=filters, limit=min(int(limit), MAX_PAGE))
        out = []
        for r in rows:
            m = self.get_merge(r["merge_id"])
            if m:
                out.append(m)
        return out

    # -- facts ------------------------------------------------------------
    def put_fact(self, fact: KnowledgeFact) -> tuple[KnowledgeFact, bool]:
        row, created = self._upsert("memory_facts", "fact_id", {
            "fact_id": fact.fact_id, "subject_id": fact.subject_id,
            "predicate": fact.predicate,
            "object_value": fact.object_value,
            "data_type": fact.data_type.value, "units": fact.units,
            "currency": fact.currency, "valid_from": fact.valid_from,
            "valid_to": fact.valid_to, "recorded_at": fact.recorded_at,
            "source_refs_json": self._j(
                [s.as_dict() for s in fact.source_refs]),
            "evidence_refs_json": self._j(
                [e.as_dict() for e in fact.evidence_refs]),
            "claim_refs_json": self._j(list(fact.claim_refs)),
            "verification_state": fact.verification_state,
            "assessment_json": self._j(fact.assessment.as_dict()),
            "status": fact.status.value,
            "superseded_by": fact.superseded_by,
            "supersession_reason": fact.supersession_reason,
            "review_state": fact.review_state.value,
            "derivation_json": (self._j(fact.derivation.as_dict())
                                if fact.derivation else None),
            "metadata_json": self._j(dict(fact.metadata)),
            "content_digest": fact.content_digest,
            "version": fact.version,
            "namespace": self._namespace,
        })
        self.index_document(
            "fact", fact.fact_id,
            f"{fact.predicate} {fact.subject_id}",
            f"{fact.object_value or ''} {fact.currency or ''} "
            f"{fact.units or ''} {fact.verification_state}")
        return _fact_from_row(row), created

    def get_fact(self, fact_id: str) -> KnowledgeFact | None:
        row = self._repo("memory_facts").get(fact_id)
        return _fact_from_row(row) if row else None

    def list_facts(
        self, *, subject_id: str | None = None,
        predicate: str | None = None,
        verification_state: str | None = None,
        status: str | None = None, limit: int = MAX_PAGE,
        offset: int = 0,
    ) -> list[KnowledgeFact]:
        filters = []
        if subject_id:
            filters.append(FilterSpec("subject_id", "eq", subject_id))
        if predicate:
            filters.append(FilterSpec("predicate", "eq", predicate))
        if verification_state:
            filters.append(FilterSpec("verification_state", "eq",
                                      verification_state))
        if status:
            filters.append(FilterSpec("status", "eq", status))
        rows = self._repo("memory_facts").list(
            filters=filters, limit=min(int(limit), MAX_PAGE),
            offset=int(offset))
        return [_fact_from_row(r) for r in rows]

    def count_facts(self, *, verification_state: str | None = None,
                    status: str | None = None) -> int:
        filters = []
        if verification_state:
            filters.append(FilterSpec("verification_state", "eq",
                                      verification_state))
        if status:
            filters.append(FilterSpec("status", "eq", status))
        return self._repo("memory_facts").count(filters=filters)

    # -- relationships ----------------------------------------------------
    def put_relationship(self, rel: KnowledgeRelationship
                         ) -> tuple[KnowledgeRelationship, bool]:
        row, created = self._upsert("memory_relationships", "rel_id", {
            "rel_id": rel.rel_id, "from_id": rel.from_id,
            "to_id": rel.to_id, "rel_type": rel.rel_type,
            "valid_from": rel.valid_from, "valid_to": rel.valid_to,
            "status": rel.status.value,
            "evidence_refs_json": self._j(
                [e.as_dict() for e in rel.evidence_refs]),
            "source_refs_json": self._j(
                [s.as_dict() for s in rel.source_refs]),
            "properties_json": self._j(dict(rel.properties)),
            "content_digest": rel.content_digest,
            "created_at": rel.created_at, "updated_at": rel.updated_at,
            "version": rel.version,
            "namespace": self._namespace,
        })
        if created:
            self.index_document(
                "relationship", rel.rel_id,
                f"{rel.rel_type} {rel.from_id} {rel.to_id}",
                json.dumps(dict(rel.properties), default=str))
        return _rel_from_row(row), created

    def get_relationship(self, rel_id: str) -> KnowledgeRelationship | None:
        row = self._repo("memory_relationships").get(rel_id)
        return _rel_from_row(row) if row else None

    def list_relationships(
        self, *, from_id: str | None = None, to_id: str | None = None,
        rel_type: str | None = None, status: str | None = None,
        limit: int = MAX_PAGE, offset: int = 0,
    ) -> list[KnowledgeRelationship]:
        filters = []
        if from_id:
            filters.append(FilterSpec("from_id", "eq", from_id))
        if to_id:
            filters.append(FilterSpec("to_id", "eq", to_id))
        if rel_type:
            filters.append(FilterSpec("rel_type", "eq", rel_type))
        if status:
            filters.append(FilterSpec("status", "eq", status))
        rows = self._repo("memory_relationships").list(
            filters=filters, limit=min(int(limit), MAX_PAGE),
            offset=int(offset))
        return [_rel_from_row(r) for r in rows]

    # -- events -----------------------------------------------------------
    def put_event(self, event: KnowledgeEvent
                  ) -> tuple[KnowledgeEvent, bool]:
        row, created = self._upsert("memory_events", "event_id", {
            "event_id": event.event_id,
            "event_type": event.event_type.value, "title": event.title,
            "occurred_at": event.occurred_at,
            "published_at": event.published_at,
            "recorded_at": event.recorded_at,
            "dedup_key": event.dedup_key or "",
            "entity_ids_json": self._j(list(event.entity_ids)),
            "instrument_ids_json": self._j(list(event.instrument_ids)),
            "evidence_refs_json": self._j(
                [e.as_dict() for e in event.evidence_refs]),
            "source_refs_json": self._j(
                [s.as_dict() for s in event.source_refs]),
            "status": event.status.value,
            "revision_of": event.revision_of,
            "payload_json": self._j(dict(event.payload)),
            "content_digest": event.content_digest,
            "version": event.version,
            "namespace": self._namespace,
        })
        if created:
            self.index_document("event", event.event_id, event.title,
                                " ".join(event.entity_ids))
        return _event_from_row(row), created

    def get_event(self, event_id: str) -> KnowledgeEvent | None:
        row = self._repo("memory_events").get(event_id)
        return _event_from_row(row) if row else None

    def find_event_by_dedup(self, dedup_key: str) -> KnowledgeEvent | None:
        rows = self._repo("memory_events").list(
            filters=[FilterSpec("dedup_key", "eq", dedup_key)], limit=1)
        return _event_from_row(rows[0]) if rows else None

    def list_events(
        self, *, event_type: str | None = None,
        entity_id: str | None = None, since: str | None = None,
        until: str | None = None, limit: int = MAX_PAGE,
        offset: int = 0,
    ) -> list[KnowledgeEvent]:
        filters = []
        if event_type:
            filters.append(FilterSpec("event_type", "eq", event_type))
        if since:
            filters.append(FilterSpec("occurred_at", "gte", since))
        if until:
            filters.append(FilterSpec("occurred_at", "lt", until))
        rows = self._repo("memory_events").list(
            filters=filters, sorts=(),
            limit=min(int(limit * 3 if entity_id else limit),
                      MAX_PAGE * 3),
            offset=int(offset))
        events = [_event_from_row(r) for r in rows]
        if entity_id:
            events = [e for e in events if entity_id in e.entity_ids]
        # deterministic ordering: newest first, stable by id
        events.sort(key=lambda e: (e.occurred_at, e.event_id),
                    reverse=True)
        return events[:limit]

    # -- analyses ---------------------------------------------------------
    def put_analysis(self, ana: KnowledgeAnalysis
                     ) -> tuple[KnowledgeAnalysis, bool]:
        row, created = self._upsert("memory_analyses", "analysis_id", {
            "analysis_id": ana.analysis_id,
            "analysis_type": ana.analysis_type.value,
            "title": ana.title,
            "subject_ids_json": self._j(list(ana.subject_ids)),
            "input_refs_json": self._j(list(ana.input_refs)),
            "evidence_refs_json": self._j(
                [e.as_dict() for e in ana.evidence_refs]),
            "claim_refs_json": self._j(list(ana.claim_refs)),
            "methodology_version": ana.methodology_version,
            "assumptions_json": self._j(list(ana.assumptions)),
            "evaluated_at": ana.evaluated_at,
            "model_info_json": (self._j(dict(ana.model_info))
                                if ana.model_info else None),
            "outputs_json": self._j(dict(ana.outputs)),
            "limitations": ana.limitations,
            "verification_state": ana.verification_state,
            "reproducibility_json": self._j(dict(ana.reproducibility)),
            "status": ana.status.value, "version": ana.version,
            "created_at": ana.created_at,
            "namespace": self._namespace,
        })
        if created:
            self.index_document("analysis", ana.analysis_id, ana.title,
                                " ".join(ana.subject_ids))
        return _analysis_from_row(row), created

    def get_analysis(self, analysis_id: str) -> KnowledgeAnalysis | None:
        row = self._repo("memory_analyses").get(analysis_id)
        return _analysis_from_row(row) if row else None

    def list_analyses(self, *, analysis_type: str | None = None,
                      subject_id: str | None = None,
                      limit: int = MAX_PAGE,
                      offset: int = 0) -> list[KnowledgeAnalysis]:
        filters = []
        if analysis_type:
            filters.append(FilterSpec("analysis_type", "eq",
                                      analysis_type))
        rows = self._repo("memory_analyses").list(
            filters=filters, limit=min(int(limit), MAX_PAGE),
            offset=int(offset))
        out = [_analysis_from_row(r) for r in rows]
        if subject_id:
            out = [a for a in out if subject_id in a.subject_ids]
        return out

    # -- observations -----------------------------------------------------
    def put_observation(self, obs: KnowledgeObservation
                        ) -> tuple[KnowledgeObservation, bool]:
        row, created = self._upsert("memory_observations",
                                    "observation_id", {
            "observation_id": obs.observation_id,
            "kind": obs.kind.value, "subject": obs.subject,
            "metric": obs.metric, "value": obs.value,
            "observed_at": obs.observed_at, "valid_at": obs.valid_at,
            "evidence_refs_json": self._j(
                [e.as_dict() for e in obs.evidence_refs]),
            "metadata_json": self._j(dict(obs.metadata)),
            "content_digest": obs.content_digest,
            "namespace": self._namespace,
        })
        return _obs_from_row(row), created

    def get_observation(self, observation_id: str
                        ) -> KnowledgeObservation | None:
        row = self._repo("memory_observations").get(observation_id)
        return _obs_from_row(row) if row else None

    def list_observations(self, *, kind: str | None = None,
                          subject: str | None = None,
                          limit: int = MAX_PAGE) -> list:
        filters = []
        if kind:
            filters.append(FilterSpec("kind", "eq", kind))
        if subject:
            filters.append(FilterSpec("subject", "eq", subject))
        rows = self._repo("memory_observations").list(
            filters=filters, limit=min(int(limit), MAX_PAGE))
        return [_obs_from_row(r) for r in rows]

    # -- revisions / snapshots -------------------------------------------
    def add_revision(self, rev: KnowledgeRevision) -> bool:
        _, created = self._upsert("memory_revisions", "revision_id", {
            "revision_id": rev.revision_id,
            "object_type": rev.object_type, "object_id": rev.object_id,
            "version": rev.version, "change_kind": rev.change_kind.value,
            "snapshot_json": self._j(dict(rev.snapshot)),
            "changed_fields_json": self._j(list(rev.changed_fields)),
            "changed_at": rev.changed_at, "actor": rev.actor,
            "note": rev.note, "namespace": self._namespace,
        })
        return created

    def list_revisions(self, object_type: str, object_id: str,
                       *, limit: int = MAX_PAGE) -> list:
        rows = self._repo("memory_revisions").list(
            filters=[FilterSpec("object_type", "eq", object_type),
                     FilterSpec("object_id", "eq", object_id)],
            sorts=(), limit=min(int(limit), MAX_PAGE))
        from .models import ChangeKind
        out = []
        for r in rows:
            out.append(KnowledgeRevision(
                revision_id=r["revision_id"],
                object_type=r["object_type"], object_id=r["object_id"],
                version=int(r["version"]),
                change_kind=ChangeKind.coerce(r["change_kind"]),
                snapshot=_loads(r.get("snapshot_json"), {}),
                changed_fields=tuple(
                    _loads(r.get("changed_fields_json"), [])),
                changed_at=r["changed_at"], actor=r["actor"],
                note=r.get("note"),
            ))
        out.sort(key=lambda x: (x.version, x.changed_at))
        return out

    def put_snapshot(self, snap: KnowledgeSnapshot
                     ) -> tuple[KnowledgeSnapshot, bool]:
        row, created = self._upsert("memory_snapshots", "snapshot_id", {
            "snapshot_id": snap.snapshot_id, "scope": snap.scope,
            "subject": snap.subject, "as_of": snap.as_of,
            "mode": snap.mode, "digest": snap.digest,
            "rows_json": self._j([dict(r) for r in snap.rows]),
            "created_at": snap.created_at,
            "namespace": self._namespace,
        })
        if not created:
            stored = KnowledgeSnapshot(
                snapshot_id=row["snapshot_id"], scope=row["scope"],
                subject=row.get("subject"), as_of=row["as_of"],
                mode=row["mode"], digest=row["digest"],
                rows=tuple(_loads(row.get("rows_json"), [])),
                created_at=row["created_at"])
            return stored, False
        return snap, True

    def get_snapshot(self, snapshot_id: str) -> KnowledgeSnapshot | None:
        row = self._repo("memory_snapshots").get(snapshot_id)
        if not row:
            return None
        return KnowledgeSnapshot(
            snapshot_id=row["snapshot_id"], scope=row["scope"],
            subject=row.get("subject"), as_of=row["as_of"],
            mode=row["mode"], digest=row["digest"],
            rows=tuple(_loads(row.get("rows_json"), [])),
            created_at=row["created_at"])

    # -- collections ------------------------------------------------------
    def put_collection(self, col: KnowledgeCollection
                       ) -> tuple[KnowledgeCollection, bool]:
        row, created = self._upsert("memory_collections", "collection_id", {
            "collection_id": col.collection_id, "name": col.name,
            "description": col.description,
            "tags_json": self._j(list(col.tags)),
            "access_policy_json": self._j(dict(col.access_policy)),
            "content_digest": col.content_digest,
            "created_at": col.created_at, "updated_at": col.updated_at,
            "version": col.version, "namespace": self._namespace,
        })
        if not created and row.get("content_digest") != col.content_digest:
            row = self._repo("memory_collections").update(
                col.collection_id, {
                    "name": col.name, "description": col.description,
                    "tags_json": self._j(list(col.tags)),
                    "access_policy_json": self._j(
                        dict(col.access_policy)),
                    "content_digest": col.content_digest,
                    "updated_at": col.updated_at,
                    "version": col.version,
                })
            created = False
        return KnowledgeCollection(
            collection_id=row["collection_id"], name=row["name"],
            description=row.get("description", ""),
            tags=tuple(_loads(row.get("tags_json"), [])),
            access_policy=_loads(row.get("access_policy_json"), {}),
            created_at=row["created_at"], updated_at=row["updated_at"],
            version=int(row["version"])), created

    def get_collection(self, collection_id: str) -> KnowledgeCollection | None:
        row = self._repo("memory_collections").get(collection_id)
        if not row:
            return None
        return KnowledgeCollection(
            collection_id=row["collection_id"], name=row["name"],
            description=row.get("description", ""),
            tags=tuple(_loads(row.get("tags_json"), [])),
            access_policy=_loads(row.get("access_policy_json"), {}),
            created_at=row["created_at"], updated_at=row["updated_at"],
            version=int(row["version"]))

    def add_member(self, collection_id: str, object_type: str,
                   object_id: str, *, added_by: str = "system"
                   ) -> bool:
        mid = content_hash({"c": collection_id, "t": object_type,
                            "o": object_id})[:32]
        _, created = self._upsert("memory_collection_members",
                                  "member_id", {
            "member_id": f"mem-{mid}", "collection_id": collection_id,
            "object_type": object_type, "object_id": object_id,
            "added_at": utcnow_iso(), "added_by": added_by,
            "namespace": self._namespace,
        })
        return created

    def list_members(self, collection_id: str, *,
                     object_type: str | None = None,
                     limit: int = MAX_PAGE) -> list[dict[str, Any]]:
        filters = [FilterSpec("collection_id", "eq", collection_id)]
        if object_type:
            filters.append(FilterSpec("object_type", "eq", object_type))
        return self._repo("memory_collection_members").list(
            filters=filters, limit=min(int(limit), MAX_PAGE))

    # -- policies ---------------------------------------------------------
    def put_policy(self, policy: Any) -> bool:
        _, created = self._upsert("memory_policies", "policy_id", {
            "policy_id": policy.policy_id, "kind": policy.kind,
            "version": policy.version,
            "definition_json": self._j(dict(policy.definition)),
            "active": 1 if policy.active else 0,
            "created_at": policy.created_at,
            "namespace": self._namespace,
        })
        return created

    def get_policy(self, policy_id: str) -> Any | None:
        row = self._repo("memory_policies").get(policy_id)
        if not row:
            return None
        from .models import KnowledgePolicy
        return KnowledgePolicy(
            kind=row["kind"], version=row["version"],
            definition=_loads(row.get("definition_json"), {}),
            created_at=row["created_at"],
            active=bool(row.get("active", 1)))

    # -- ingestion --------------------------------------------------------
    def put_ingestion_batch(self, batch: Mapping[str, Any]) -> None:
        self._upsert("memory_ingestion", "batch_id", dict(batch))

    def get_ingestion_batch(self, batch_id: str) -> dict[str, Any] | None:
        return self._repo("memory_ingestion").get(batch_id)

    def add_ingestion_item(self, item: Mapping[str, Any]) -> None:
        self._upsert("memory_ingestion_items", "item_id",
                     dict(item))

    def list_ingestion_items(self, batch_id: str) -> list[dict[str, Any]]:
        return self._repo("memory_ingestion_items").list(
            filters=[FilterSpec("batch_id", "eq", batch_id)],
            sorts=(), limit=MAX_PAGE)

    # -- task context -----------------------------------------------------
    def put_task_context(self, ctx: TaskContext) -> tuple[TaskContext, bool]:
        row, created = self._upsert("memory_task_context", "task_id", {
            "task_id": ctx.task_id, "workspace": ctx.workspace,
            "objective": ctx.objective,
            "entity_ids_json": self._j(list(ctx.entity_ids)),
            "preferences_json": self._j(dict(ctx.preferences)),
            "intermediate_json": self._j(dict(ctx.intermediate)),
            "state": ctx.state, "created_at": ctx.created_at,
            "updated_at": ctx.updated_at, "expires_at": ctx.expires_at,
            "namespace": self._namespace,
        })
        if not created and row.get("updated_at") != ctx.updated_at:
            row = self._repo("memory_task_context").update(
                ctx.task_id, {
                    "objective": ctx.objective,
                    "entity_ids_json": self._j(list(ctx.entity_ids)),
                    "preferences_json": self._j(dict(ctx.preferences)),
                    "intermediate_json": self._j(
                        dict(ctx.intermediate)),
                    "state": ctx.state, "updated_at": ctx.updated_at,
                    "expires_at": ctx.expires_at,
                })
        return TaskContext(
            task_id=row["task_id"], workspace=row["workspace"],
            objective=row["objective"],
            entity_ids=tuple(_loads(row.get("entity_ids_json"), [])),
            preferences=_loads(row.get("preferences_json"), {}),
            intermediate=_loads(row.get("intermediate_json"), {}),
            state=row["state"], created_at=row["created_at"],
            updated_at=row["updated_at"], expires_at=row.get("expires_at"),
        ), created

    def get_task_context(self, task_id: str) -> TaskContext | None:
        row = self._repo("memory_task_context").get(task_id)
        if not row:
            return None
        return TaskContext(
            task_id=row["task_id"], workspace=row["workspace"],
            objective=row["objective"],
            entity_ids=tuple(_loads(row.get("entity_ids_json"), [])),
            preferences=_loads(row.get("preferences_json"), {}),
            intermediate=_loads(row.get("intermediate_json"), {}),
            state=row["state"], created_at=row["created_at"],
            updated_at=row["updated_at"], expires_at=row.get("expires_at"))

    def list_task_contexts(self, *, workspace: str | None = None,
                           state: str | None = None,
                           limit: int = MAX_PAGE) -> list[TaskContext]:
        filters = []
        if workspace:
            filters.append(FilterSpec("workspace", "eq", workspace))
        if state:
            filters.append(FilterSpec("state", "eq", state))
        rows = self._repo("memory_task_context").list(
            filters=filters, limit=min(int(limit), MAX_PAGE))
        out = []
        for r in rows:
            ctx = self.get_task_context(r["task_id"])
            if ctx:
                out.append(ctx)
        return out

    # -- cleanup runs -----------------------------------------------------
    def put_cleanup_run(self, run: Mapping[str, Any]) -> None:
        self._upsert("memory_cleanup_runs", "run_id", dict(run))

    def list_cleanup_runs(self, *, limit: int = 50) -> list[dict[str, Any]]:
        return self._repo("memory_cleanup_runs").list(
            limit=min(int(limit), MAX_PAGE))

    # -- search docs / lexical -------------------------------------------
    def index_document(self, object_type: str, object_id: str,
                       title: str, body: str = "") -> None:
        """Keep the fallback doc table and the FTS index in sync."""
        doc_id = f"{object_type}:{object_id}"
        text = f"{title}\n{body}".strip()
        self._upsert("memory_search_docs", "doc_id", {
            "doc_id": doc_id, "object_type": object_type,
            "object_id": object_id, "title": str(title)[:1024],
            "body": str(body)[:8192], "updated_at": utcnow_iso(),
            "namespace": self._namespace,
        })
        if self.fts_supported:
            self._fts_exec(
                "DELETE FROM memory_fts WHERE object_type=? AND "
                "object_id=?", (object_type, object_id))
            self._fts_exec(
                "INSERT INTO memory_fts(object_type, object_id, text) "
                "VALUES (?, ?, ?)", (object_type, object_id, text))

    def deindex_document(self, object_type: str, object_id: str) -> None:
        doc_id = f"{object_type}:{object_id}"
        self._repo("memory_search_docs").delete(doc_id, force=True)
        self._fts_exec(
            "DELETE FROM memory_fts WHERE object_type=? AND object_id=?",
            (object_type, object_id))

    def fts_search(self, query: str, *, object_types: Sequence[str] = (),
                   limit: int = 50) -> list[dict[str, Any]]:
        """FTS5 MATCH search — caller must have checked ``fts_supported``."""
        match = build_match_query(query)
        rows = self._engine.query(
            "SELECT object_type, object_id, bm25(memory_fts) AS rank "
            "FROM memory_fts WHERE memory_fts MATCH ? ORDER BY rank "
            "LIMIT ?", (match, min(int(limit), MAX_PAGE)))
        out = []
        for r in rows:
            if object_types and r["object_type"] not in object_types:
                continue
            out.append({"object_type": r["object_type"],
                        "object_id": r["object_id"],
                        "rank": float(r["rank"])})
        return out

    def like_search(self, query: str, *, object_types: Sequence[str] = (),
                    limit: int = 50) -> list[dict[str, Any]]:
        """Portable fallback: substring match over indexed docs."""
        needle = str(query).strip().lower()
        term = f"%{needle}%"
        filters = [FilterSpec("title", "like", term)]
        rows = self._repo("memory_search_docs").list(
            filters=filters, limit=min(int(limit), MAX_PAGE))
        out = []
        for r in rows:
            if object_types and r["object_type"] not in object_types:
                continue
            hit = r
            body = (r.get("body") or "").lower()
            if needle not in body and needle not in (r.get("title") or "") \
                    .lower():
                continue
            out.append({"object_type": hit["object_type"],
                        "object_id": hit["object_id"], "rank": 0.0})
        if len(out) < limit:
            more = self._repo("memory_search_docs").list(
                filters=[FilterSpec("body", "like", term)],
                limit=min(int(limit), MAX_PAGE))
            seen = {(o["object_type"], o["object_id"]) for o in out}
            for r in more:
                key = (r["object_type"], r["object_id"])
                if key in seen:
                    continue
                if object_types and r["object_type"] not in object_types:
                    continue
                out.append({"object_type": r["object_type"],
                            "object_id": r["object_id"], "rank": 0.0})
        return out[:limit]

    # -- health / stats ---------------------------------------------------
    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for schema in SCHEMAS:
            out[schema.name] = self._repo(schema.name).count()
        return out

    def counts_by(self, table: str, column: str) -> dict[str, int]:
        """Grouped counts via distinct filter probes (bounded)."""
        rows = self._repo(table).list(
            filters=(), limit=MAX_PAGE, sorts=())
        tally: dict[str, int] = {}
        for r in rows:
            key = str(r.get(column))
            tally[key] = tally.get(key, 0) + 1
        return tally

    def storage_bytes(self) -> int:
        """Approximate row payload size (bounded sample × count)."""
        total = 0
        for schema in SCHEMAS:
            rows = self._repo(schema.name).list(limit=200)
            for r in rows:
                total += len(json.dumps(r, default=str))
        return total
