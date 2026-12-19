"""Retrieval: structured + lexical (+ hybrid) with transparent ranking.

Ranking components are exposed per result — never a single opaque
score:

``score = 0.45·lexical + 0.25·exact_id + 0.15·recency + 0.15·evidence``
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .entities import EntityRegistry
from .errors import RetrievalLimitError
from .events import EventRepository
from .facts import FactRepository
from .models import (
    KnowledgeAnalysis,
    KnowledgeEntity,
    KnowledgeEvent,
    KnowledgeFact,
    utcnow_iso,
)
from .relationships import RelationshipRepository
from .store import MemoryStore, MAX_PAGE
from .types import RetrievalMethod

#: search query bounds
MAX_QUERY_CHARS = 256
MAX_TERMS = 12


@dataclass
class RetrievalItem:
    object_type: str            # entity | fact | event | analysis | …
    object_id: str
    title: str
    method: RetrievalMethod
    match_reason: str
    score: float
    components: dict[str, float] = field(default_factory=dict)
    verification_state: str | None = None
    evidence_count: int = 0
    temporal_relevance: float | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "object_type": self.object_type,
            "object_id": self.object_id, "title": self.title,
            "method": self.method.value,
            "match_reason": self.match_reason,
            "score": round(self.score, 4),
            "components": {k: round(v, 4)
                           for k, v in self.components.items()},
            "verification_state": self.verification_state,
            "evidence_count": self.evidence_count,
            "temporal_relevance": self.temporal_relevance,
        }


@dataclass
class RetrievalResult:
    query: str
    items: list[RetrievalItem]
    methods_used: list[str]
    total_candidates: int
    limit: int
    offset: int
    took_ms: float
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "items": [i.as_dict() for i in self.items],
            "methods_used": self.methods_used,
            "total_candidates": self.total_candidates,
            "limit": self.limit, "offset": self.offset,
            "took_ms": round(self.took_ms, 2),
            "notes": self.notes,
        }


def _validate_query(query: str) -> str:
    q = str(query or "").strip()
    if not q:
        raise RetrievalLimitError("empty query")
    if len(q) > MAX_QUERY_CHARS:
        raise RetrievalLimitError(
            "query too long",
            context={"max": MAX_QUERY_CHARS, "len": len(q)})
    if len(q.split()) > MAX_TERMS:
        raise RetrievalLimitError(
            "too many query terms",
            context={"max": MAX_TERMS})
    return q


def _recency_score(iso_ts: str | None, now: str | None = None) -> float:
    """1.0 for today, decaying ~10% per month — bounded [0.1, 1.0]."""
    if not iso_ts:
        return 0.5
    now = now or utcnow_iso()
    try:
        from datetime import datetime
        a = datetime.fromisoformat(now)
        b = datetime.fromisoformat(iso_ts)
        days = max(0.0, (a - b).total_seconds() / 86400.0)
        return max(0.1, min(1.0, 1.0 / (1.0 + days / 30.0)))
    except ValueError:
        return 0.5


class MemoryRetrievalService:
    """Structured + lexical retrieval with hybrid re-ranking.

    ``search()`` runs structured filters (always available) and adds
    lexical matches (FTS5 when available, LIKE fallback otherwise);
    the chosen lexical method is reported in ``methods_used``.
    """

    def __init__(
        self,
        store: MemoryStore,
        entities: EntityRegistry,
        facts: FactRepository,
        relationships: RelationshipRepository,
        events: EventRepository,
        *,
        analyses: Any | None = None,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._entities = entities
        self._facts = facts
        self._relationships = relationships
        self._events = events
        self._analyses = analyses
        self._emit = emit or (lambda t, p: None)
        self._latencies: list[float] = []

    @property
    def last_latency_ms(self) -> float | None:
        return self._latencies[-1] if self._latencies else None

    @property
    def average_latency_ms(self) -> float | None:
        if not self._latencies:
            return None
        return sum(self._latencies) / len(self._latencies)

    # ------------------------------------------------------------------
    def _load_object(self, object_type: str, object_id: str
                     ) -> tuple[str, str, str | None, int, dict] | None:
        """(title, verification_state, when, evidence_count, payload)"""
        if object_type == "entity":
            ent = self._store.get_entity(object_id)
            if not ent:
                return None
            return (ent.canonical_name, None, ent.updated_at,
                    len(ent.evidence_refs), ent.as_dict())
        if object_type == "fact":
            f = self._store.get_fact(object_id)
            if not f:
                return None
            title = f"{f.predicate}={f.object_value or '∅'}"
            return (title, f.verification_state, f.recorded_at,
                    len(f.evidence_refs), f.as_dict())
        if object_type == "event":
            e = self._store.get_event(object_id)
            if not e:
                return None
            return (e.title, None, e.occurred_at,
                    len(e.evidence_refs), e.as_dict())
        if object_type == "analysis":
            a = self._store.get_analysis(object_id)
            if not a:
                return None
            return (a.title, a.verification_state, a.evaluated_at,
                    len(a.evidence_refs), a.as_dict())
        if object_type == "relationship":
            r = self._store.get_relationship(object_id)
            if not r:
                return None
            title = f"{r.rel_type} {r.from_id}→{r.to_id}"
            return (title, None, r.updated_at,
                    len(r.evidence_refs), r.as_dict())
        if object_type == "observation":
            o = self._store.get_observation(object_id)
            if not o:
                return None
            return (f"{o.subject}.{o.metric}", None, o.observed_at,
                    len(o.evidence_refs), o.as_dict())
        return None

    def _lexical(self, query: str, *, limit: int,
                 object_types: Sequence[str] = ()
                 ) -> tuple[list[dict[str, Any]], str]:
        if self._store.fts_supported:
            try:
                return (self._store.fts_search(
                    query, object_types=object_types, limit=limit),
                    RetrievalMethod.LEXICAL_FTS5.value)
            except Exception:  # noqa: BLE001 — fall through
                pass
        return (self._store.like_search(
            query, object_types=object_types, limit=limit),
            RetrievalMethod.LEXICAL_FALLBACK.value)

    # ------------------------------------------------------------------
    def search(
        self,
        query: str | None = None,
        *,
        object_types: Sequence[str] = (),
        verification_state: str | None = None,
        subject_id: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 25,
        offset: int = 0,
        use_lexical: bool = True,
    ) -> RetrievalResult:
        """Hybrid structured + lexical retrieval with transparent
        ranking components."""
        started = time.perf_counter()
        limit = max(1, min(int(limit), MAX_PAGE))
        offset = max(0, int(offset))
        notes: list[str] = []
        candidates: dict[tuple[str, str], dict[str, Any]] = {}
        methods: list[str] = [RetrievalMethod.STRUCTURED.value]

        q = _validate_query(query) if query else None

        # --- structured component ---------------------------------------
        if subject_id or verification_state or not q:
            for f in self._facts.search(
                    subject_id=subject_id,
                    verification_state=verification_state,
                    limit=MAX_PAGE):
                if object_types and "fact" not in object_types:
                    break
                if since and f.recorded_at < since:
                    continue
                if until and f.recorded_at >= until:
                    continue
                candidates[("fact", f.fact_id)] = {
                    "match_reason": "structured:fact_filter",
                    "exact": 1.0,
                }
        if subject_id and (not object_types or "entity" in object_types):
            ent = self._store.get_entity(subject_id)
            if ent:
                candidates[("entity", ent.entity_id)] = {
                    "match_reason": "structured:subject",
                    "exact": 1.0,
                }
        if q and (not object_types or "entity" in object_types):
            for ent in self._entities.search(query=q, limit=50):
                candidates[("entity", ent.entity_id)] = {
                    "match_reason": "structured:entity_name",
                    "exact": 1.0 if q.lower() in
                    ent.canonical_name.lower() else 0.6,
                }
        if q and (not object_types or "event" in object_types):
            # structured event prefilter by title substring
            for ev in self._events.search(limit=MAX_PAGE):
                if q.lower() in ev.title.lower():
                    if since and ev.occurred_at < since:
                        continue
                    if until and ev.occurred_at >= until:
                        continue
                    candidates[("event", ev.event_id)] = {
                        "match_reason": "structured:event_title",
                        "exact": 0.8,
                    }

        # --- lexical component ------------------------------------------
        lexical_used = None
        if q and use_lexical:
            hits, lexical_used = self._lexical(
                q, limit=MAX_PAGE,
                object_types=object_types or (
                    "entity", "fact", "event", "analysis",
                    "relationship"))
            for hit in hits:
                key = (hit["object_type"], hit["object_id"])
                entry = candidates.get(key)
                if entry is None:
                    candidates[key] = {
                        "match_reason": f"lexical:{lexical_used}",
                        "exact": 0.0,
                    }
                else:
                    entry["match_reason"] += f"+{lexical_used}"
            if lexical_used:
                methods.append(lexical_used)
        if q and use_lexical and lexical_used is None:
            notes.append("lexical unavailable")

        # --- materialize + score ----------------------------------------
        total = 0
        scored: list[RetrievalItem] = []
        for (otype, oid), meta in sorted(candidates.items()):
            loaded = self._load_object(otype, oid)
            if loaded is None:
                notes.append(f"missing object: {otype}:{oid}")
                continue
            title, vstate, when, ev_count, payload = loaded
            if verification_state and vstate and \
                    vstate != verification_state:
                continue
            if since and when and when < since:
                continue
            if until and when and when >= until:
                continue
            total += 1
            lexical_part = 1.0 if (
                q and q.lower() in title.lower()) else (
                0.6 if meta["match_reason"].startswith("lexical")
                else 0.0)
            if not q:
                lexical_part = 0.0
            recency = _recency_score(when)
            evidence = min(1.0, ev_count / 3.0)
            exact = float(meta.get("exact", 0.0))
            score = (0.45 * lexical_part + 0.25 * exact +
                     0.15 * recency + 0.15 * evidence)
            scored.append(RetrievalItem(
                object_type=otype, object_id=oid, title=title,
                method=(RetrievalMethod.HYBRID
                        if len(methods) > 1 and lexical_part > 0
                        else RetrievalMethod.STRUCTURED),
                match_reason=meta["match_reason"],
                score=score,
                components={"lexical": lexical_part, "exact_id": exact,
                            "recency": recency,
                            "evidence_quality": evidence},
                verification_state=vstate, evidence_count=ev_count,
                temporal_relevance=round(recency, 3),
                payload=payload,
            ))
        scored.sort(key=lambda i: (-i.score, i.object_id))
        page = scored[offset:offset + limit]
        took = (time.perf_counter() - started) * 1000
        self._latencies.append(took)
        result = RetrievalResult(
            query=q or "", items=page, methods_used=methods,
            total_candidates=total, limit=limit, offset=offset,
            took_ms=took, notes=notes)
        self._emit("memory.retrieval_completed", {
            "schema": "memory.v1",
            "methods": methods, "candidates": total,
            "returned": len(page), "took_ms": round(took, 2),
        })
        return result

    # ------------------------------------------------------------------
    def related_to(self, entity_id: str, *, limit: int = 50
                   ) -> dict[str, Any]:
        """All known relationships of an entity (+ endpoints)."""
        rels = self._relationships.all_of(entity_id, limit=limit)
        out = []
        for r in rels:
            other = r.to_id if r.from_id == entity_id else r.from_id
            other_ent = self._store.get_entity(other)
            out.append({
                "rel_id": r.rel_id, "rel_type": r.rel_type,
                "direction": "out" if r.from_id == entity_id else "in",
                "other_id": other,
                "other_name": (other_ent.canonical_name
                               if other_ent else None),
                "valid_from": r.valid_from, "valid_to": r.valid_to,
                "status": r.status.value,
                "evidence_count": len(r.evidence_refs),
            })
        return {"entity_id": entity_id, "relationships": out,
                "count": len(out)}

    def instruments_of(self, organization_id: str) -> list[dict[str, Any]]:
        """Instruments associated with an organization (via verified
        ``instrument`` identifiers + LISTED_ON relationships)."""
        ent = self._store.get_entity(organization_id)
        out: list[dict[str, Any]] = []
        if ent:
            for ident in ent.identifiers:
                if ident.id_type == "instrument":
                    out.append({"instrument_id": ident.id_value,
                                "exchange": ident.exchange,
                                "via": "identifier"})
        for r in self._relationships.query(
                from_id=organization_id, rel_type="LISTED_ON",
                limit=50):
            out.append({"entity_id": r.to_id, "via": "relationship",
                        "evidence": len(r.evidence_refs)})
        return out

    def events_for(self, entity_id: str, *, since: str | None = None,
                   until: str | None = None,
                   limit: int = 50) -> list[KnowledgeEvent]:
        return self._events.search(entity_id=entity_id, since=since,
                                   until=until, limit=limit)

    def facts_for(self, subject_id: str, *,
                  verification_state: str | None = None,
                  limit: int = 50) -> list[KnowledgeFact]:
        return self._facts.search(subject_id=subject_id,
                                  verification_state=verification_state,
                                  limit=limit)


class SemanticSearchService:
    """Pluggable semantic retrieval — honest availability reporting.

    * No provider registered → ``status()`` reports
      ``available=False`` and ``search()`` raises
      ``RetrievalLimitError``-style honest error (never pretends);
    * a real ``EmbeddingProvider`` (omar_data interface) can be bound;
      embeddings are stored with model id + dimension metadata and
      validated on write;
    * a deterministic test double may be injected for interface
      tests — it is labelled ``is_test_double=True`` in status and
      never described as a semantic model in production;
    * candidate retrieval is bounded (``max_candidates``) and uses
      cosine similarity over stored vectors only — no fabricated
      vectors are ever created.
    """

    def __init__(self, store: MemoryStore, *,
                 provider: Any | None = None,
                 namespace: str = "memory.semantic",
                 min_score: float = 0.3,
                 max_candidates: int = 500) -> None:
        self._store = store
        self._provider = provider
        self._namespace = namespace
        self._min_score = float(min_score)
        self._max_candidates = min(int(max_candidates), 2000)
        self._vector_store: Any | None = None
        self._dimension: int | None = None

    def bind(self, provider: Any) -> None:
        """Attach an embedding provider (real or test double)."""
        if provider is None:
            raise ValueError("provider required")
        dim = int(provider.dimension)
        if dim <= 0 or dim > 4096:
            raise ValueError(f"invalid embedding dimension: {dim}")
        self._provider = provider
        self._dimension = dim
        engine = self._store.engine
        if engine is not None:
            from omar_data.vectors import SqliteVectorStore
            self._vector_store = SqliteVectorStore(
                engine, dimension=dim)

    @property
    def bound(self) -> bool:
        return self._provider is not None

    def status(self) -> dict[str, Any]:
        is_test = bool(getattr(self._provider, "is_test_double", False)
                       or getattr(self._provider, "model_id", "")
                       .startswith("test-"))
        return {
            "implemented": True,
            "available": self._provider is not None,
            "configured": self._provider is not None,
            "operational": False,      # no live verification here
            "live_verified": False,
            "provider_id": getattr(self._provider, "model_id", None),
            "dimension": self._dimension,
            "is_test_double": is_test,
            "min_score": self._min_score,
            "note": ("no embedding provider bound — semantic "
                     "retrieval unavailable; structured/lexical used"
                     if self._provider is None else
                     "provider bound; interface-tested only — not "
                     "live-verified"),
        }

    def index(self, object_type: str, object_id: str,
              text: str) -> dict[str, Any]:
        """Embed and store a document vector (requires provider)."""
        if self._provider is None or self._vector_store is None:
            raise RuntimeError(
                "semantic index unavailable: no embedding provider bound")
        from omar_data.vectors import VectorRecord
        vec = list(self._provider.embed([str(text)]))[0]
        if len(vec) != self._dimension:
            raise ValueError(
                f"embedding dimension mismatch: {len(vec)} != "
                f"{self._dimension}")
        rec = VectorRecord(
            id=f"{object_type}:{object_id}",
            namespace=self._namespace,
            vector=tuple(float(x) for x in vec),
            metadata={"object_type": object_type,
                      "object_id": object_id,
                      "model_id": str(
                          getattr(self._provider, "model_id", ""))},
            model=str(getattr(self._provider, "model_id", "")),
        )
        stored = self._vector_store.upsert(rec)
        return {"key": stored.id, "dimension": len(stored.vector),
                "model_id": stored.model or rec.metadata.get("model_id")}

    def search(self, query: str, *, limit: int = 10,
               min_score: float | None = None
               ) -> list[dict[str, Any]]:
        if self._provider is None or self._vector_store is None:
            raise RuntimeError(
                "semantic search unavailable: no embedding provider bound "
                "— use structured/lexical retrieval instead")
        vec = list(self._provider.embed([str(query)]))[0]
        if len(vec) != self._dimension:
            raise ValueError("query embedding dimension mismatch")
        threshold = (self._min_score if min_score is None
                     else float(min_score))
        matches = self._vector_store.search(
            [float(x) for x in vec], namespace=self._namespace,
            k=max(1, min(int(limit), 100)), metric="cosine",
            min_score=threshold)
        out = []
        for m in matches[:limit]:
            meta = dict(m.record.metadata or {})
            out.append({
                "object_type": meta.get("object_type"),
                "object_id": meta.get("object_id"),
                "score": round(float(m.score), 4),
                "model_id": m.record.model or meta.get("model_id"),
                "method": RetrievalMethod.SEMANTIC.value,
            })
        return out
