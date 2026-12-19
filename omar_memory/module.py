"""MemoryKnowledgeModule — Phase 1.6 CoreEngine integration.

Registers the ``memory.*`` service family, reads module-scoped
config, publishes versioned ``memory.*`` events **after** durable
persistence, and reports honest health through the core rollup.

Wiring rules:

* persistence exclusively from ``data.infrastructure`` (no second
  database; FTS5 through the shared ``data.database`` engine);
* ``evidence.truth`` is **required** — knowledge stays linked to
  evidence and verification states come from ``omar_evidence``;
* ``ai.inference`` is optional — deterministic memory operations
  never depend on it;
* event publication failures are isolated (committed data never
  rolled back by a subscriber error).
"""

from __future__ import annotations

import time
from dataclasses import replace as dc_replace
from typing import Any, Mapping

from omar_core import (
    DependencyKind,
    DependencySpec,
    HealthStatus,
    ModuleContext,
    ModuleHealth,
    ModuleMetadata,
    ServiceLifetime,
)
from omar_core.module import Module

from .analysis import AnalysisRepository, ObservationRepository, \
    TaskContextRepository
from .collections import CollectionService
from .context import ContextAssemblyService
from .entities import EntityRegistry
from .errors import MemoryDependencyError
from .events import EventRepository
from .facts import FactRepository
from .graph import KnowledgeGraph
from .ingestion import (
    DEFAULT_ADMISSION_POLICIES,
    KnowledgeIngestionPipeline,
)
from .learning import MemoryLearningService
from .monitor import MemoryMonitor
from .audit import MemoryAuditService
from .relationships import RelationshipRepository
from .resolution import EntityResolutionService
from .retrieval import MemoryRetrievalService, SemanticSearchService
from .retention import RetentionService
from .store import MemoryStore
from .temporal import TemporalMemoryService
from .types import AdmissionPolicy, ContextKind, RetentionClass
from .updates import MemoryUpdateEngine

SERVICE_IDS = (
    "memory.entity_registry",
    "memory.fact_repository",
    "memory.relationship_repository",
    "memory.event_repository",
    "memory.analyses",
    "memory.observations",
    "memory.task_context",
    "memory.ingestion",
    "memory.update",
    "memory.entity_resolution",
    "memory.graph",
    "memory.retrieval",
    "memory.lexical_search",
    "memory.semantic_search",
    "memory.context_assembly",
    "memory.learning",
    "memory.temporal",
    "memory.collections",
    "memory.retention",
    "memory.audit",
    "memory.monitor",
)


class MemoryKnowledgeModule(Module):
    """Owns the memory & knowledge layer for one engine."""

    metadata = ModuleMetadata(
        id="memory.knowledge",
        name="Memory & Knowledge Infrastructure",
        version="1.6.0",
        api_version=">=1.0,<2.0",
        description=(
            "Persistent, structured, queryable, versioned, "
            "evidence-linked financial knowledge: entities, facts, "
            "relationships, events, analyses, ingestion, retrieval, "
            "context assembly, time travel and retention — built on "
            "omar_data persistence and omar_evidence guarantees."
        ),
        dependencies=(
            DependencySpec(
                name="events",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="publishes memory.* lifecycle events",
            ),
            DependencySpec(
                name="config",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="module-scoped settings with safe defaults",
            ),
            DependencySpec(
                name="data.infrastructure",
                kind=DependencyKind.MODULE,
                required=True,
                reason="all persistence via data.repository / "
                       "data.database (no second store)",
            ),
            DependencySpec(
                name="evidence.truth",
                kind=DependencyKind.MODULE,
                required=True,
                reason="verification states, conflicts and evidence "
                       "links come from omar_evidence — memory never "
                       "bypasses it",
            ),
            DependencySpec(
                name="ai.inference",
                kind=DependencyKind.SERVICE,
                required=False,
                reason="optional extraction/explanation — deterministic "
                       "memory operations never need it",
            ),
        ),
        capabilities=(
            "memory.entities:register",
            "memory.ingestion:run",
            "memory.retrieval:search",
            "memory.context:assemble",
            "memory.temporal:query",
            "memory.graph:traverse",
        ),
        tags=("memory", "knowledge", "phase-1.6"),
    )

    def __init__(self) -> None:
        self._context: ModuleContext | None = None
        self._init_error: str | None = None
        self._initialized = False
        self._store: MemoryStore | None = None
        self._monitor: MemoryMonitor | None = None
        self._entities: EntityRegistry | None = None
        self._resolution: EntityResolutionService | None = None
        self._facts: FactRepository | None = None
        self._relationships: RelationshipRepository | None = None
        self._events: EventRepository | None = None
        self._analyses: AnalysisRepository | None = None
        self._observations: ObservationRepository | None = None
        self._task_context: TaskContextRepository | None = None
        self._updates: MemoryUpdateEngine | None = None
        self._ingestion: KnowledgeIngestionPipeline | None = None
        self._graph: KnowledgeGraph | None = None
        self._retrieval: MemoryRetrievalService | None = None
        self._semantic: SemanticSearchService | None = None
        self._context_asm: ContextAssemblyService | None = None
        self._learning: MemoryLearningService | None = None
        self._temporal: TemporalMemoryService | None = None
        self._collections: CollectionService | None = None
        self._retention: RetentionService | None = None
        self._audit: MemoryAuditService | None = None
        self._policies: dict[str, AdmissionPolicy] = dict(
            DEFAULT_ADMISSION_POLICIES)

    # ------------------------------------------------------------------
    def _emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        """Publish an event; failures never touch committed data."""
        if self._monitor is not None:
            try:
                self._monitor.incr(f"event.{topic}")
            except Exception:  # noqa: BLE001
                pass
        if self._context is None:
            return
        try:
            self._context.emit(topic, dict(payload))
        except Exception:  # noqa: BLE001 — isolation boundary
            if self._monitor is not None:
                self._monitor.record_event_failure(topic)

    # ------------------------------------------------------------------
    def initialize(self, context: ModuleContext) -> None:
        self._context = context
        self._init_error = None
        try:
            self._build()
            self._initialized = True
        except Exception as exc:  # noqa: BLE001 — surfaced via health
            self._initialized = False
            self._init_error = f"{type(exc).__name__}: {exc}"
            raise

    def _build(self) -> None:
        assert self._context is not None
        ctx = self._context
        cfg = dict(ctx.config or {})

        # -- persistence (omar_data only) ---------------------------------
        try:
            repos = ctx.resolve("data.repository")
        except Exception as exc:
            raise MemoryDependencyError(
                "data.repository unavailable — register "
                "DataInfrastructureModule before MemoryKnowledgeModule"
            ) from exc
        engine = ctx.try_resolve("data.database")
        namespace = str(cfg.get("namespace", "memory"))
        self._store = MemoryStore(repos, namespace=namespace,
                                  engine=engine)
        self._store.ensure_schemas()

        # -- required evidence module (verified via its services) --------
        if not ctx.has_service("evidence.registry"):
            raise MemoryDependencyError(
                "evidence.truth services unavailable — register "
                "EvidenceTruthModule before MemoryKnowledgeModule")

        self._monitor = MemoryMonitor()

        def emit(topic: str, payload: Mapping[str, Any]) -> None:
            self._emit(topic, payload)

        # -- core domain services -----------------------------------------
        self._entities = EntityRegistry(self._store, emit=emit)
        self._resolution = EntityResolutionService(self._entities,
                                                   emit=emit)
        self._facts = FactRepository(self._store, emit=emit)
        self._relationships = RelationshipRepository(
            self._store, emit=emit,
            require_evidence=bool(
                (cfg.get("relationships") or {}).get(
                    "require_evidence", True)))
        self._events = EventRepository(self._store, emit=emit)
        self._analyses = AnalysisRepository(self._store, emit=emit)
        self._observations = ObservationRepository(self._store,
                                                   emit=emit)
        self._task_context = TaskContextRepository(self._store,
                                                   emit=emit)

        # -- optional evidence services (verification wiring) --------------
        verifier = claims = conflicts = None
        try:
            verifier = ctx.try_resolve("claims.verifier")
            claims = ctx.try_resolve("claims.registry")
            conflicts = ctx.try_resolve("conflicts.detector")
        except Exception:  # noqa: BLE001 — optional enrichment
            pass

        self._updates = MemoryUpdateEngine(
            self._store, self._facts, self._relationships,
            emit=emit, verifier=verifier, claims=claims,
            conflicts=conflicts)

        # -- admission policies (config overrides on documented defaults) --
        for kind, pol in (cfg.get("admission") or {}).items():
            try:
                self._policies[str(kind).lower()] = \
                    AdmissionPolicy.coerce(str(pol))
            except ValueError:
                pass

        self._ingestion = KnowledgeIngestionPipeline(
            self._store, self._entities, self._resolution,
            self._facts, self._relationships, self._events,
            self._analyses, self._observations, self._updates,
            emit=emit, default_policies=self._policies)

        # -- graph (bounds from policy) ------------------------------------
        pcfg = cfg.get("policy") or {}
        gcfg = pcfg.get("graph") or {}
        self._graph = KnowledgeGraph(
            self._store, emit=emit,
            max_depth=int(gcfg.get("max_depth", 6)),
            max_nodes=int(gcfg.get("max_nodes", 500)))

        # -- retrieval + semantic -------------------------------------------
        self._retrieval = MemoryRetrievalService(
            self._store, self._entities, self._facts,
            self._relationships, self._events,
            analyses=self._analyses, emit=emit)
        scfg = cfg.get("semantic") or {}
        self._semantic = SemanticSearchService(
            self._store,
            namespace=str(scfg.get("namespace", "memory.semantic")),
            min_score=float(scfg.get("min_score", 0.3)),
            max_candidates=int(scfg.get("max_candidates", 500)))
        provider_ref = scfg.get("provider")
        if provider_ref and ctx.has_service(str(provider_ref)):
            try:
                self._semantic.bind(ctx.resolve(str(provider_ref)))
            except Exception:  # noqa: BLE001 — semantic stays optional
                pass

        self._context_asm = ContextAssemblyService(
            self._store, self._retrieval, emit=emit,
            default_budget_tokens=int(
                (cfg.get("context") or {}).get("budget_tokens", 2000)))

        self._learning = MemoryLearningService(
            self._store, self._facts, self._relationships,
            self._ingestion, verifier=verifier, claims=claims,
            emit=emit,
            default_policy=AdmissionPolicy.coerce(str(
                cfg.get("default_admission", "require_evidence"))))

        self._temporal = TemporalMemoryService(self._store, emit=emit)
        self._collections = CollectionService(self._store, emit=emit)
        self._retention = RetentionService(
            self._store, graph=self._graph, emit=emit)

        provenance = ctx.try_resolve("data.provenance")
        self._audit = MemoryAuditService(provenance)

        # -- optional AI binding (extraction/explanation only) -------------
        ai_cfg = cfg.get("ai") or {}
        self._ai_inference = None
        if ai_cfg.get("enabled") and ctx.has_service("ai.inference"):
            try:
                self._ai_inference = ctx.resolve("ai.inference")
            except Exception:  # noqa: BLE001 — AI stays optional
                self._ai_inference = None

        # -- honest capability flags ----------------------------------------
        self._monitor.set_capability(
            "structured_retrieval", implemented=True, available=True,
            configured=True, operational=True, live_verified=True)
        self._monitor.set_capability(
            "lexical_fts5",
            implemented=True, available=self._store.fts_supported,
            configured=self._store.fts_supported,
            operational=self._store.fts_supported,
            live_verified=False,
            note=("LIKE fallback active" if not self._store.fts_supported
                  else "FTS5 index active"))
        sem = self._semantic.status()
        self._monitor.set_capability(
            "semantic_search", implemented=True,
            available=bool(sem["available"]),
            configured=bool(sem["configured"]),
            operational=False, live_verified=False,
            note=sem["note"])
        self._monitor.set_capability(
            "ai_assisted_extraction", implemented=True,
            available=self._ai_inference is not None,
            configured=bool(ai_cfg.get("enabled")),
            operational=False, live_verified=False,
            note="AI optional — deterministic paths unaffected")

        self._register_services()

    # ------------------------------------------------------------------
    def _register_services(self) -> None:
        assert self._context is not None
        ctx = self._context
        pairs = (
            ("memory.entity_registry", self._entities, EntityRegistry,
             "canonical entities, aliases, identifiers, merges"),
            ("memory.fact_repository", self._facts, FactRepository,
             "versioned fact memory with append-only history"),
            ("memory.relationship_repository", self._relationships,
             RelationshipRepository,
             "temporal evidence-backed relationships"),
            ("memory.event_repository", self._events, EventRepository,
             "deduplicated historical events"),
            ("memory.analyses", self._analyses, AnalysisRepository,
             "reproducible analytical memories"),
            ("memory.observations", self._observations,
             ObservationRepository,
             "operational memory with secret redaction"),
            ("memory.task_context", self._task_context,
             TaskContextRepository,
             "workspace-scoped short-lived task context"),
            ("memory.ingestion", self._ingestion,
             KnowledgeIngestionPipeline,
             "deterministic 18-step idempotent ingestion"),
            ("memory.update", self._updates, MemoryUpdateEngine,
             "add/confirm/revise/supersede/contradict decisions"),
            ("memory.entity_resolution", self._resolution,
             EntityResolutionService,
             "normalize/match/ambiguity — never auto-merge"),
            ("memory.graph", self._graph, KnowledgeGraph,
             "bounded persistent knowledge graph"),
            ("memory.retrieval", self._retrieval,
             MemoryRetrievalService,
             "structured + lexical hybrid retrieval"),
            ("memory.lexical_search", self._store, MemoryStore,
             "FTS5 with LIKE fallback (honest degradation)"),
            ("memory.semantic_search", self._semantic,
             SemanticSearchService,
             "pluggable embeddings — honest availability"),
            ("memory.context_assembly", self._context_asm,
             ContextAssemblyService,
             "budgeted, labelled, provenance-preserving context"),
            ("memory.learning", self._learning, MemoryLearningService,
             "admission-controlled knowledge learning"),
            ("memory.temporal", self._temporal,
             TemporalMemoryService,
             "as-of queries, snapshots, no look-ahead"),
            ("memory.collections", self._collections, CollectionService,
             "workspaces referencing canonical knowledge"),
            ("memory.retention", self._retention, RetentionService,
             "dry-run-first retention and archival"),
            ("memory.audit", self._audit, MemoryAuditService,
             "audit via data.provenance (memory namespace)"),
            ("memory.monitor", self._monitor, MemoryMonitor,
             "counters, latencies, capability flags"),
        )
        for name, instance, interface, purpose in pairs:
            if instance is None:
                continue
            ctx.register(
                name,
                lambda inst=instance: inst,
                lifetime=ServiceLifetime.SINGLETON,
                interface=interface,
                metadata={"purpose": purpose},
            )

    # ------------------------------------------------------------------
    def activate(self) -> None:
        self._emit("memory.module.activated", {
            "module": self.metadata.id,
            "version": self.metadata.version,
        })

    def suspend(self, reason: str) -> None:
        self._emit("memory.module.suspended", {"reason": reason})

    def resume(self) -> None:
        self._emit("memory.module.resumed", {})

    def shutdown(self, reason: str) -> None:
        self._emit("memory.module.stopped", {"reason": reason})
        self._initialized = False

    # ------------------------------------------------------------------
    def health(self) -> ModuleHealth:
        if not self._initialized or self._store is None:
            return ModuleHealth(
                status=HealthStatus.FAILED,
                message=self._init_error or "not initialized",
                details={"initialized": False},
            )
        try:
            counts = self._store.counts()
            sem = (self._semantic.status()
                   if self._semantic else {"available": False})
            details = {
                "entities": counts.get("memory_entities", 0),
                "facts": counts.get("memory_facts", 0),
                "relationships": counts.get("memory_relationships", 0),
                "events": counts.get("memory_events", 0),
                "analyses": counts.get("memory_analyses", 0),
                "observations": counts.get("memory_observations", 0),
                "edges": counts.get("memory_edges", 0),
                "collections": counts.get("memory_collections", 0),
                "verified_facts": counts.get("memory_facts", 0) and
                self._store.count_facts(verification_state="verified"),
                "disputed_facts": self._store.count_facts(
                    verification_state="disputed"),
                "fts5_available": self._store.fts_supported,
                "semantic_available": bool(sem.get("available")),
                "semantic_is_test_double": bool(
                    sem.get("is_test_double")),
                "audit_available": bool(
                    self._audit and self._audit.available),
                "ai_available": self._ai_inference is not None,
                "services": list(SERVICE_IDS),
            }
            return ModuleHealth(
                status=HealthStatus.OK,
                message=(f"{details['entities']} entities / "
                         f"{details['facts']} facts / "
                         f"{details['events']} events"),
                details=details,
            )
        except Exception as exc:  # noqa: BLE001 — health never raises
            return ModuleHealth(
                status=HealthStatus.DEGRADED,
                message=f"health inspection failed: "
                        f"{type(exc).__name__}",
                details={"error": str(exc)[:200]},
            )

    # ------------------------------------------------------------------
    def status_report(self) -> dict[str, Any]:
        """Full observability snapshot (counts/status only)."""
        if self._store is None:
            return {"initialized": False}
        counts = self._store.counts()
        sem = self._semantic.status() if self._semantic else {}
        by_state = self._facts.by_state() if self._facts else {}
        return {
            "initialized": True,
            "counts": counts,
            "facts_by_verification": by_state,
            "semantic_search": sem,
            "capabilities": self._monitor.capabilities()
            if self._monitor else {},
            "monitor": self._monitor.snapshot(counts=counts)
            if self._monitor else {},
            "retrieval_latency": (
                self._retrieval.timing_snapshot()
                if hasattr(self._retrieval, "timing_snapshot")
                else {"last_ms": self._retrieval.last_latency_ms,
                      "avg_ms": self._retrieval.average_latency_ms}
                if self._retrieval else None),
            "context_latency_ms": (
                self._context_asm.last_latency_ms
                if self._context_asm else None),
            "admission_policies": {k: v.value
                                   for k, v in self._policies.items()},
            "graph": self._graph.stats() if self._graph else {},
            "retention": self._retention.stats()
            if self._retention else {},
            "learning": self._learning.stats()
            if self._learning else {},
            "audit_available": bool(self._audit and self._audit.available),
            "fts5_available": self._store.fts_supported,
        }

    # convenience API ----------------------------------------------------
    @property
    def entities(self) -> EntityRegistry:
        if self._entities is None:
            raise MemoryDependencyError("module not initialized")
        return self._entities

    @property
    def resolution(self) -> EntityResolutionService:
        if self._resolution is None:
            raise MemoryDependencyError("module not initialized")
        return self._resolution

    @property
    def facts(self) -> FactRepository:
        if self._facts is None:
            raise MemoryDependencyError("module not initialized")
        return self._facts

    @property
    def relationships(self) -> RelationshipRepository:
        if self._relationships is None:
            raise MemoryDependencyError("module not initialized")
        return self._relationships

    @property
    def events(self) -> EventRepository:
        if self._events is None:
            raise MemoryDependencyError("module not initialized")
        return self._events

    @property
    def analyses(self) -> AnalysisRepository:
        if self._analyses is None:
            raise MemoryDependencyError("module not initialized")
        return self._analyses

    @property
    def observations(self) -> ObservationRepository:
        if self._observations is None:
            raise MemoryDependencyError("module not initialized")
        return self._observations

    @property
    def task_context(self) -> TaskContextRepository:
        if self._task_context is None:
            raise MemoryDependencyError("module not initialized")
        return self._task_context

    @property
    def ingestion(self) -> KnowledgeIngestionPipeline:
        if self._ingestion is None:
            raise MemoryDependencyError("module not initialized")
        return self._ingestion

    @property
    def updates(self) -> MemoryUpdateEngine:
        if self._updates is None:
            raise MemoryDependencyError("module not initialized")
        return self._updates

    @property
    def graph(self) -> KnowledgeGraph:
        if self._graph is None:
            raise MemoryDependencyError("module not initialized")
        return self._graph

    @property
    def retrieval(self) -> MemoryRetrievalService:
        if self._retrieval is None:
            raise MemoryDependencyError("module not initialized")
        return self._retrieval

    @property
    def semantic(self) -> SemanticSearchService:
        if self._semantic is None:
            raise MemoryDependencyError("module not initialized")
        return self._semantic

    @property
    def context_assembly(self) -> ContextAssemblyService:
        if self._context_asm is None:
            raise MemoryDependencyError("module not initialized")
        return self._context_asm

    @property
    def learning(self) -> MemoryLearningService:
        if self._learning is None:
            raise MemoryDependencyError("module not initialized")
        return self._learning

    @property
    def temporal(self) -> TemporalMemoryService:
        if self._temporal is None:
            raise MemoryDependencyError("module not initialized")
        return self._temporal

    @property
    def collections(self) -> CollectionService:
        if self._collections is None:
            raise MemoryDependencyError("module not initialized")
        return self._collections

    @property
    def retention(self) -> RetentionService:
        if self._retention is None:
            raise MemoryDependencyError("module not initialized")
        return self._retention

    @property
    def monitor(self) -> MemoryMonitor:
        if self._monitor is None:
            raise MemoryDependencyError("module not initialized")
        return self._monitor

    @property
    def audit(self) -> MemoryAuditService:
        if self._audit is None:
            raise MemoryDependencyError("module not initialized")
        return self._audit

    # -- module-level convenience methods (examples/tests) ---------------
    def create_entity(self, entity_type: str, name: str,
                      **kwargs: Any):
        return self.entities.create(entity_type, name, **kwargs)

    def resolve_entity(self, name: str, **kwargs: Any):
        return self.resolution.resolve(name, **kwargs)

    def record_fact(self, subject_id: str, predicate: str,
                    value: Any = None, **kwargs: Any):
        return self.facts.record(subject_id, predicate, value,
                                 **kwargs)

    def record_relationship(self, from_id: str, to_id: str,
                            rel_type: str, **kwargs: Any):
        return self.relationships.record(from_id, to_id, rel_type,
                                         **kwargs)

    def record_event(self, event_type: str, title: str,
                     occurred_at: str, **kwargs: Any):
        return self.events.record(event_type, title, occurred_at,
                                  **kwargs)

    def update_knowledge(self, incoming: Any, **kwargs: Any):
        """Apply the update engine to an incoming knowledge object
        (add/confirm/revise/supersede/contradict — history kept)."""
        return self.updates.apply(incoming, **kwargs)

    def assemble_context(self, objective: str, **kwargs: Any):
        return self.context_assembly.assemble(objective, **kwargs)

    def ingest_knowledge(self, payload: Any, **kwargs: Any):
        return self.ingestion.ingest(payload, **kwargs)

    def retrieve_context(self, objective: str, **kwargs: Any):
        return self.context_assembly.assemble(objective, **kwargs)

    def reconstruct_as_of(self, entity_id: str, at: str,
                          **kwargs: Any):
        return self.temporal.entity_as_of(entity_id, at, **kwargs)

    def get_entity(self, entity_id: str):
        return self.entities.get(entity_id)

    def search_entities(self, query: str | None = None,
                        **kwargs: Any):
        return self.entities.search(query=query, **kwargs)

    def get_fact(self, fact_id: str):
        return self.facts.get(fact_id)

    def search_facts(self, subject_id: str | None = None,
                     **kwargs: Any):
        return self.facts.search(subject_id=subject_id, **kwargs)

    def query_relationships(self, **kwargs: Any):
        return self.relationships.query(**kwargs)

    def create_collection(self, name: str, **kwargs: Any):
        stored, _created = self.collections.create(name, **kwargs)
        return stored

    def add_to_collection(self, collection_id: str,
                          object_id: str, **kwargs: Any):
        if object_id.startswith("ent-"):
            otype = "entity"
        elif object_id.startswith("fact-"):
            otype = "fact"
        elif object_id.startswith("evt-"):
            otype = "event"
        elif object_id.startswith("ana-"):
            otype = "analysis"
        elif object_id.startswith("ev-"):
            otype = "evidence"
        elif object_id.startswith("col-"):
            otype = "collection"
        else:
            from .errors import CollectionError
            raise CollectionError(
                f"cannot infer object type for {object_id!r}",
                context={"object_id": object_id})
        return self.collections.add(collection_id, otype,
                                    object_id, **kwargs)

    def get_collection(self, collection_id: str):
        return self.collections.get(collection_id)

    def search_events(self, query: str | None = None,
                      **kwargs: Any):
        """Event search; ``query`` is a case-insensitive title/type
        substring filter (full lexical ranking lives in retrieval).
        """
        rows = self.events.search(**kwargs)
        if not query:
            return rows
        q = str(query).strip().lower()
        return [e for e in rows
                if q in e.title.lower()
                or q in e.event_type.value]

    def revise_fact(self, fact_id: str, *, value: Any = ..., 
                    **kwargs: Any):
        return self.facts.revise(fact_id, value=value, **kwargs)

    def fact_as_of(self, fact_id: str, at: str, **kwargs: Any):
        return self.temporal.fact_as_of(fact_id, at, **kwargs)

    def create_snapshot(self, *, at: str | None = None,
                        scope: str = "all",
                        subject: str | None = None,
                        **kwargs: Any):
        from .models import utcnow_iso
        return self.temporal.snapshot(
            scope, subject, at or utcnow_iso(), **kwargs)

    def revisions_of(self, object_type: str, object_id: str,
                     **kwargs: Any):
        return self.temporal.revisions_of(
            object_type, object_id, **kwargs)

    def run_integrity_check(self) -> dict[str, Any]:
        graph_ok = self.graph.integrity_check() if self._graph else {}
        store_counts = (self._store.counts() if self._store else {})
        problems: list[str] = []
        if not graph_ok.get("ok", True):
            problems.append("graph")
        # dangling fact subjects
        if self._store:
            for f in self._store.list_facts(
                    status=None, limit=500):
                if f.subject_id.startswith("ent-") and \
                        self._store.get_entity(f.subject_id) is None \
                        and ":" not in f.subject_id:
                    problems.append(f"orphan_fact:{f.fact_id}")
        if self._monitor:
            for p in problems:
                self._monitor.record_integrity_error({"problem": p})
        return {
            "ok": not problems, "problems": sorted(set(problems)),
            "graph": graph_ok, "counts": store_counts,
        }

    def preview_cleanup(self, retention_class: str, **kwargs: Any):
        return self.retention.preview_cleanup(
            RetentionClass.coerce(retention_class), **kwargs)

    def execute_cleanup(self, retention_class: str, **kwargs: Any):
        return self.retention.execute_cleanup(
            RetentionClass.coerce(retention_class), **kwargs)

    def get_memory_health(self) -> dict[str, Any]:
        h = self.health()
        return {
            "status": h.status.value, "message": h.message,
            "details": h.details,
            "capabilities": (self._monitor.capabilities()
                             if self._monitor else {}),
        }
