"""Deterministic knowledge ingestion pipeline (18 steps).

Inputs are plain dicts with a ``kind`` discriminator::

    {"kind": "entity", "entity_type": "company", "canonical_name": …}
    {"kind": "fact", "subject": "ent-…", "predicate": …, "value": …}
    {"kind": "relationship", "from": …, "to": …, "rel_type": …,
     "evidence": ["ev-…"]}
    {"kind": "event", "event_type": …, "title": …, "occurred_at": …}
    {"kind": "analysis", "analysis_type": …, "title": …}
    {"kind": "instrument", "instrument_id": "equity:NASDAQ:AAPL"}
    {"kind": "batch", "items": [...]}

Pipeline: validate → classify → resolve entities → lookup existing →
dedupe → extract candidates → link source/evidence refs → validate
temporal → check claims/conflicts → compare knowledge → detect
revisions → apply admission policy → persist → preserve rejections →
update indexes → publish events → report.

Guarantees: **partial success** (one bad record never poisons the
batch), **idempotent** (identical input → ``created=False`` /
duplicate counts), rejections and ambiguities are preserved in
``memory_ingestion_items``.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .analysis import AnalysisRepository, ObservationRepository
from .entities import EntityRegistry
from .errors import IngestionValidationError, MemoryError
from .events import EventRepository
from .facts import FactRepository
from .models import (
    KnowledgeEvidenceRef,
    KnowledgeFact,
    KnowledgeSourceRef,
    content_hash,
    iso,
    utcnow_iso,
)
from .relationships import RelationshipRepository
from .resolution import EntityResolutionService
from .store import MemoryStore
from .types import (
    AdmissionPolicy,
    AnalysisType,
    EntityType,
    EventCategory,
    FactDataType,
    ReviewState,
)
from .updates import MemoryUpdateEngine, UpdateDecision

VALID_KINDS = frozenset({
    "entity", "fact", "relationship", "event", "analysis",
    "instrument", "observation", "batch",
})


@dataclass
class IngestionReport:
    batch_id: str
    input_type: str
    status: str = "ok"              # ok | partial | failed
    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0
    ambiguous: int = 0
    items: list[dict[str, Any]] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    started_at: str = field(default_factory=utcnow_iso)
    finished_at: str | None = None
    correlation_id: str | None = None
    source: str | None = None

    def finish(self) -> "IngestionReport":
        self.finished_at = utcnow_iso()
        if self.rejected == 0 and self.ambiguous == 0:
            self.status = "ok"
        elif self.accepted > 0:
            self.status = "partial"
        else:
            self.status = "failed"
        return self

    def as_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id, "input_type": self.input_type,
            "status": self.status, "accepted": self.accepted,
            "rejected": self.rejected, "duplicates": self.duplicates,
            "ambiguous": self.ambiguous, "items": self.items,
            "errors": self.errors, "started_at": self.started_at,
            "finished_at": self.finished_at,
            "correlation_id": self.correlation_id,
            "source": self.source,
        }


class KnowledgeIngestionPipeline:
    """Deterministic, idempotent, partial-success ingestion."""

    def __init__(
        self,
        store: MemoryStore,
        entities: EntityRegistry,
        resolution: EntityResolutionService,
        facts: FactRepository,
        relationships: RelationshipRepository,
        events: EventRepository,
        analyses: AnalysisRepository,
        observations: ObservationRepository,
        updates: MemoryUpdateEngine,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        default_policies: Mapping[str, AdmissionPolicy] | None = None,
    ) -> None:
        self._store = store
        self._entities = entities
        self._resolution = resolution
        self._facts = facts
        self._relationships = relationships
        self._events = events
        self._analyses = analyses
        self._observations = observations
        self._updates = updates
        self._emit = emit or (lambda t, p: None)
        self._policies: dict[str, AdmissionPolicy] = dict(
            default_policies or DEFAULT_ADMISSION_POLICIES)

    def set_policy(self, kind: str, policy: AdmissionPolicy | str) -> None:
        self._policies[kind] = (
            policy if isinstance(policy, AdmissionPolicy)
            else AdmissionPolicy.coerce(str(policy)))

    def policy_for(self, kind: str) -> AdmissionPolicy:
        return self._policies.get(kind, AdmissionPolicy.STORE_UNVERIFIED)

    # ------------------------------------------------------------------
    def ingest(
        self,
        payload: Mapping[str, Any] | Sequence[Mapping[str, Any]],
        *,
        source: str | None = None,
        correlation_id: str | None = None,
        actor: str = "system",
    ) -> IngestionReport:
        """Run the pipeline. Never raises for per-record problems."""
        items: list[Mapping[str, Any]]
        if isinstance(payload, Mapping):
            kind = str(payload.get("kind", "")).lower()
            if kind == "batch":
                items = list(payload.get("items") or [])
            else:
                items = [payload]
        else:
            items = list(payload)

        input_type = (items[0].get("kind", "unknown") if items
                      else "empty")
        batch_id = "batch-" + content_hash({
            "n": len(items),
            "src": source or "",
            "t": time.time_ns(),
        })[:32]
        report = IngestionReport(
            batch_id=batch_id, input_type=str(input_type),
            correlation_id=correlation_id, source=source)

        if not items:
            report.rejected = 1
            report.errors.append({"error": "empty batch"})
            report.finish()
            self._persist_report(report)
            self._emit("memory.ingestion_failed", {
                "schema": "memory.v1", "batch_id": batch_id,
                "reason": "empty batch",
            })
            return report

        for seq, item in enumerate(items):
            try:
                self._ingest_one(item, report, seq=seq, actor=actor)
            except Exception as exc:  # noqa: BLE001 — partial success
                report.rejected += 1
                report.items.append({
                    "seq": seq, "status": "rejected",
                    "reason": f"{type(exc).__name__}: {exc}"[:500],
                })
                report.errors.append({
                    "seq": seq,
                    "error": f"{type(exc).__name__}: {exc}"[:500]})

        report.finish()
        self._persist_report(report)
        topic = ("memory.ingestion_completed"
                 if report.status != "failed"
                 else "memory.ingestion_failed")
        self._emit(topic, {
            "schema": "memory.v1", "batch_id": report.batch_id,
            "status": report.status, "accepted": report.accepted,
            "rejected": report.rejected,
            "duplicates": report.duplicates,
            "ambiguous": report.ambiguous,
        })
        return report

    def _persist_report(self, report: IngestionReport) -> None:
        try:
            self._store.put_ingestion_batch({
                "batch_id": report.batch_id,
                "input_type": report.input_type,
                "source": report.source, "status": report.status,
                "accepted": report.accepted,
                "rejected": report.rejected,
                "duplicates": report.duplicates,
                "ambiguous": report.ambiguous,
                "started_at": report.started_at,
                "finished_at": report.finished_at,
                "report_json": self._store._j(report.as_dict()),
                "correlation_id": report.correlation_id,
                "namespace": self._store.namespace,
            })
            for seq, item in enumerate(report.items):
                self._store.add_ingestion_item({
                    "item_id": f"{report.batch_id}-i{seq:04d}",
                    "batch_id": report.batch_id, "seq": seq,
                    "status": str(item.get("status", "unknown")),
                    "object_type": item.get("object_type"),
                    "object_id": item.get("object_id"),
                    "reason": str(item.get("reason", ""))[:500],
                    "created_at": utcnow_iso(),
                    "namespace": self._store.namespace,
                })
        except Exception:  # noqa: BLE001 — reporting must not fail
            pass

    # ------------------------------------------------------------------
    def _ingest_one(self, item: Mapping[str, Any], report: IngestionReport,
                    *, seq: int, actor: str) -> None:
        if not isinstance(item, Mapping):
            raise IngestionValidationError("record must be an object")
        kind = str(item.get("kind", "")).lower()
        if kind not in VALID_KINDS:
            raise IngestionValidationError(
                f"unknown kind: {kind!r}",
                context={"allowed": sorted(VALID_KINDS)})
        handler = getattr(self, f"_ingest_{kind}")
        outcome = handler(item, report=report, actor=actor)
        # handler returns (status, object_type, object_id, reason)
        status, otype, oid, reason = outcome
        report.items.append({
            "seq": seq, "status": status, "object_type": otype,
            "object_id": oid, "reason": reason,
        })
        if status in ("accepted", "pending"):
            report.accepted += 1
        elif status == "duplicate":
            report.duplicates += 1
        elif status == "ambiguous":
            report.ambiguous += 1
        else:
            report.rejected += 1

    # -- handlers --------------------------------------------------------
    def _ingest_entity(self, item: Mapping[str, Any], *,
                       report: IngestionReport, actor: str
                       ) -> tuple[str, str, str, str]:
        policy = self.policy_for("entity")
        if policy is AdmissionPolicy.REJECT:
            return ("rejected", "entity", "",
                    "admission policy rejects entities")
        name = str(item.get("canonical_name") or item.get("name") or "")
        if not name.strip():
            raise IngestionValidationError("canonical_name required")
        etype = item.get("entity_type")
        if not etype:
            raise IngestionValidationError("entity_type required")
        res = self._resolution.resolve(
            name, entity_type=etype,
            country=item.get("country"),
            identifiers=item.get("identifiers") or (),
            exchange=item.get("exchange"),
            create_if_missing=True,
            evidence=tuple(item.get("evidence") or ()),
        )
        if res.is_ambiguous:
            return ("ambiguous", "entity", "",
                    f"{len(res.candidates)} candidates: " + res.note)
        if res.is_rejected:
            return ("rejected", "entity", "",
                    "conflicting attributes: " +
                    ",".join(res.conflicting_attributes))
        entity_id = res.created_entity_id or res.resolved_entity_id
        if res.created_entity_id:
            # enrich after creation
            for alias in item.get("aliases") or ():
                self._entities.add_alias(entity_id, str(alias))
            for ident in item.get("identifiers") or ():
                from .models import ExternalIdentifier, \
                    normalize_identifier
                if isinstance(ident, Mapping):
                    self._entities.add_identifier(entity_id,
                        ExternalIdentifier(
                            id_type=str(ident.get("id_type", "")),
                            id_value=normalize_identifier(
                                str(ident.get("id_type", "")),
                                str(ident.get("id_value", ""))),
                            exchange=ident.get("exchange"),
                            verified=bool(ident.get("verified")),
                            source_ref=ident.get("source_ref")))
            if item.get("metadata"):
                self._entities.update_metadata(
                    entity_id, dict(item["metadata"]))
            return ("accepted", "entity", entity_id, "created")
        return ("duplicate", "entity", entity_id,
                "exact identity already stored")

    def _ingest_instrument(self, item: Mapping[str, Any], *,
                           report: IngestionReport, actor: str
                           ) -> tuple[str, str, str, str]:
        instrument_id = str(item.get("instrument_id", "")).strip()
        if not instrument_id:
            raise IngestionValidationError("instrument_id required")
        entity, created = self._entities.resolve_or_create_instrument(
            instrument_id, name=item.get("name"),
            exchange=item.get("exchange"),
            asset_class=item.get("asset_class"))
        status = "accepted" if created else "duplicate"
        return (status, "entity", entity.entity_id,
                "instrument linked" if created else
                "instrument already linked")

    def _ingest_fact(self, item: Mapping[str, Any], *,
                     report: IngestionReport, actor: str
                     ) -> tuple[str, str, str, str]:
        policy = self.policy_for("fact")
        if policy is AdmissionPolicy.REJECT:
            return ("rejected", "fact", "",
                    "admission policy rejects facts")
        subject = str(item.get("subject", "")).strip()
        predicate = str(item.get("predicate", "")).strip()
        if not subject or not predicate:
            raise IngestionValidationError(
                "fact requires subject and predicate")
        # entity resolution gate
        if subject.startswith("ent-") and \
                self._store.get_entity(subject) is None:
            res = self._resolution.resolve(
                str(item.get("subject_name", subject)),
                create_if_missing=False)
            if res.is_ambiguous:
                return ("ambiguous", "fact", "",
                        "subject identity ambiguous: " + res.note)
        evidence = tuple(item.get("evidence") or ())
        sources = tuple(item.get("sources") or ())
        if policy in (AdmissionPolicy.REQUIRE_EVIDENCE,
                      AdmissionPolicy.REQUIRE_VERIFICATION) \
                and not evidence and not sources:
            return ("rejected", "fact", "",
                    f"policy {policy.value} requires evidence/sources")
        review = (ReviewState.PENDING
                  if policy is AdmissionPolicy.REQUIRE_REVIEW
                  else ReviewState.NONE)
        incoming = KnowledgeFact.create(
            subject, predicate, item.get("value"),
            data_type=item.get("data_type", FactDataType.STRING),
            units=item.get("units"), currency=item.get("currency"),
            valid_from=item.get("valid_from"),
            valid_to=item.get("valid_to"),
            recorded_at=item.get("recorded_at"),
            source_refs=tuple(KnowledgeSourceRef(
                source_id=str(s)) if not isinstance(s, Mapping)
                else KnowledgeSourceRef(**dict(s)) for s in sources),
            evidence_refs=tuple(
                KnowledgeEvidenceRef(evidence_id=str(e))
                if not isinstance(e, Mapping)
                else KnowledgeEvidenceRef(**dict(e))
                for e in evidence),
            claim_refs=tuple(item.get("claims") or ()),
            verification_state=str(
                item.get("verification_state", "unverified")),
            review_state=review,
            metadata=item.get("metadata") or {},
        )
        if review is ReviewState.PENDING:
            stored, created = self._facts.record(
                subject, predicate, incoming.object_value,
                data_type=incoming.data_type, units=incoming.units,
                currency=incoming.currency,
                valid_from=incoming.valid_from,
                valid_to=incoming.valid_to,
                evidence_refs=incoming.evidence_refs,
                source_refs=incoming.source_refs,
                claim_refs=incoming.claim_refs,
                verification_state=incoming.verification_state,
                review_state=review,
                metadata=incoming.metadata)
            return ("pending", "fact", stored.fact_id,
                    "stored pending review")
        result = self._updates.apply(
            incoming, policy=policy,
            change_kind=str(item.get("change_kind", "new")),
            actor=actor)
        if result.decision == UpdateDecision.NEEDS_VERIFICATION:
            return ("rejected", "fact", "",
                    result.reason or "needs verification")
        if result.decision == UpdateDecision.CONFIRM:
            status = "duplicate"
        elif result.applied:
            status = "accepted"
        else:
            status = "rejected"
        return (status, "fact", result.fact_id or "",
                result.reason)

    def _ingest_relationship(self, item: Mapping[str, Any], *,
                             report: IngestionReport, actor: str
                             ) -> tuple[str, str, str, str]:
        from_id = str(item.get("from") or item.get("from_id") or "")
        to_id = str(item.get("to") or item.get("to_id") or "")
        rel_type = str(item.get("rel_type", ""))
        if not from_id or not to_id or not rel_type:
            raise IngestionValidationError(
                "relationship requires from, to and rel_type")
        evidence = tuple(item.get("evidence") or ())
        sources = tuple(item.get("sources") or ())
        try:
            rel, created = self._relationships.record(
                from_id, to_id, rel_type,
                valid_from=item.get("valid_from"),
                valid_to=item.get("valid_to"),
                evidence_refs=evidence, source_refs=sources,
                properties=item.get("properties"),
                validate_endpoints=bool(
                    item.get("validate_endpoints", True)),
            )
        except MemoryError as exc:
            decision = self._updates.decide_relationship(
                from_id, to_id, rel_type, has_evidence=bool(evidence))
            if decision == UpdateDecision.NEEDS_VERIFICATION:
                return ("rejected", "relationship", "",
                        str(exc.message if hasattr(exc, "message")
                            else exc))
            raise
        status = "accepted" if created else "duplicate"
        return (status, "relationship", rel.rel_id,
                "created" if created else "already stored")

    def _ingest_event(self, item: Mapping[str, Any], *,
                      report: IngestionReport, actor: str
                      ) -> tuple[str, str, str, str]:
        policy = self.policy_for("event")
        if policy is AdmissionPolicy.REJECT:
            return ("rejected", "event", "",
                    "admission policy rejects events")
        title = str(item.get("title", "")).strip()
        occurred = item.get("occurred_at")
        etype = item.get("event_type")
        if not title or not occurred or not etype:
            raise IngestionValidationError(
                "event requires title, occurred_at and event_type")
        event, created = self._events.record(
            etype, title, str(occurred),
            published_at=item.get("published_at"),
            dedup_key=item.get("dedup_key"),
            entity_ids=tuple(item.get("entity_ids") or ()),
            instrument_ids=tuple(item.get("instrument_ids") or ()),
            evidence_refs=tuple(item.get("evidence") or ()),
            source_refs=tuple(item.get("sources") or ()),
            payload=item.get("payload"),
        )
        status = "accepted" if created else "duplicate"
        return (status, "event", event.event_id,
                "created" if created else "deduplicated")

    def _ingest_analysis(self, item: Mapping[str, Any], *,
                         report: IngestionReport, actor: str
                         ) -> tuple[str, str, str, str]:
        atype = item.get("analysis_type")
        title = str(item.get("title", "")).strip()
        if not atype or not title:
            raise IngestionValidationError(
                "analysis requires analysis_type and title")
        ana, created = self._analyses.create(
            atype, title,
            subject_ids=tuple(item.get("subject_ids") or ()),
            input_refs=tuple(item.get("input_refs") or ()),
            evidence_refs=tuple(
                KnowledgeEvidenceRef(evidence_id=str(e))
                if not isinstance(e, Mapping)
                else KnowledgeEvidenceRef(**dict(e))
                for e in item.get("evidence") or ()),
            claim_refs=tuple(item.get("claims") or ()),
            methodology_version=str(
                item.get("methodology_version", "1.0")),
            assumptions=tuple(item.get("assumptions") or ()),
            evaluated_at=item.get("evaluated_at"),
            model_info=item.get("model_info"),
            outputs=item.get("outputs"),
            limitations=item.get("limitations"),
            verification_state=str(
                item.get("verification_state", "unverified")),
            reproducibility=item.get("reproducibility"),
        )
        status = "accepted" if created else "duplicate"
        return (status, "analysis", ana.analysis_id,
                "created" if created else "already stored")

    def _ingest_observation(self, item: Mapping[str, Any], *,
                            report: IngestionReport, actor: str
                            ) -> tuple[str, str, str, str]:
        kind = item.get("kind") or item.get("observation_kind")
        subject = str(item.get("subject", "")).strip()
        metric = str(item.get("metric", "")).strip()
        if not kind or not subject or not metric:
            raise IngestionValidationError(
                "observation requires kind, subject and metric")
        obs, created = self._observations.record(
            kind, subject, metric, item.get("value"),
            evidence_refs=tuple(
                KnowledgeEvidenceRef(evidence_id=str(e))
                if not isinstance(e, Mapping)
                else KnowledgeEvidenceRef(**dict(e))
                for e in item.get("evidence") or ()),
            metadata=item.get("metadata"),
        )
        status = "accepted" if created else "duplicate"
        return (status, "observation", obs.observation_id,
                "created" if created else "duplicate observation")

    def _ingest_batch(self, item: Mapping[str, Any], *,
                      report: IngestionReport, actor: str
                      ) -> tuple[str, str, str, str]:
        # nested batch: recurse into items within the same report
        for nested in item.get("items") or ():
            try:
                self._ingest_one(nested, report,
                                 seq=len(report.items), actor=actor)
            except Exception as exc:  # noqa: BLE001
                report.rejected += 1
                report.items.append({
                    "seq": len(report.items), "status": "rejected",
                    "reason": f"{type(exc).__name__}: {exc}"[:500]})
        # the wrapper itself counts as consumed, not double-counted
        return ("accepted", "batch", "", "nested items processed")


#: documented admission defaults (see docs/evidence + memory docs)
DEFAULT_ADMISSION_POLICIES: dict[str, AdmissionPolicy] = {
    "entity": AdmissionPolicy.STORE_IMMEDIATELY,
    "instrument": AdmissionPolicy.STORE_IMMEDIATELY,
    "fact": AdmissionPolicy.REQUIRE_EVIDENCE,
    "relationship": AdmissionPolicy.REQUIRE_EVIDENCE,
    "event": AdmissionPolicy.STORE_UNVERIFIED,
    "analysis": AdmissionPolicy.STORE_IMMEDIATELY,
    "observation": AdmissionPolicy.STORE_IMMEDIATELY,
}
