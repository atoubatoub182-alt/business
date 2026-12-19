"""Context assembly for ``omar_ai`` — the smallest useful, traceable
set of knowledge for a task.

Pipeline: parse objective → identify entities → retrieve facts →
evidence/claims → events → historical analyses → exclude invalid →
identify contradictions → preserve uncertainty → rank → enforce
budget → deduplicate → preserve references → structured output →
record which memories were used.

Labels are **honest** (never upgraded by inclusion):

VERIFIED FACT / SUPPORTED CLAIM / DISPUTED INFORMATION /
UNVERIFIED INFORMATION / HISTORICAL OBSERVATION /
AI-GENERATED HYPOTHESIS / DERIVED CALCULATION / UNKNOWN

Budget overruns drop the *lowest-ranked* items of non-disputed
sections first and always report what was omitted.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .errors import ContextAssemblyError
from .models import (
    KnowledgeAnalysis,
    KnowledgeEntity,
    KnowledgeEvent,
    KnowledgeFact,
    utcnow_iso,
)
from .retrieval import MemoryRetrievalService
from .store import MemoryStore
from .types import ContextKind, ContextLabel

#: approximate chars per token for budgeting (documented estimate)
CHARS_PER_TOKEN = 4
DEFAULT_BUDGET_TOKENS = 2000
#: share of the budget reserved for disputed/contradictory material —
#: contradictions are never the first thing cut
DISPUTE_RESERVE = 0.2


def label_for(fact: KnowledgeFact, *, as_of: str | None = None
              ) -> ContextLabel:
    """Honest label from stored state — inclusion never upgrades it."""
    # temporal validity outranks verification when the fact is no
    # longer valid at the requested instant
    if as_of and fact.valid_to and fact.valid_to <= as_of:
        return ContextLabel.HISTORICAL_OBSERVATION
    if fact.derivation is not None and \
            fact.derivation.method == "ai_extraction":
        if fact.verification_state == "verified":
            return ContextLabel.VERIFIED_FACT
        return ContextLabel.AI_HYPOTHESIS
    if fact.verification_state == "verified":
        return ContextLabel.VERIFIED_FACT
    if fact.verification_state in ("strongly_supported", "supported",
                                   "partially_supported"):
        return ContextLabel.SUPPORTED_CLAIM
    if fact.verification_state in ("disputed", "contradicted"):
        return ContextLabel.DISPUTED_INFORMATION
    if fact.derivation is not None and \
            fact.derivation.method in ("deterministic", "system_derived"):
        return ContextLabel.DERIVED_CALCULATION
    if fact.verification_state in ("unverified", "insufficient_evidence",
                                   "not_applicable", "outdated",
                                   "invalid_evidence"):
        return ContextLabel.UNVERIFIED_INFORMATION
    return ContextLabel.UNKNOWN


@dataclass
class ContextItem:
    section: str
    label: ContextLabel
    object_type: str
    object_id: str
    text: str
    references: list[str] = field(default_factory=list)
    verification_state: str | None = None
    relevance: float = 0.0
    evidence_quality: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "section": self.section, "label": self.label.value,
            "object_type": self.object_type,
            "object_id": self.object_id, "text": self.text,
            "references": list(self.references),
            "verification_state": self.verification_state,
            "relevance": round(self.relevance, 4),
            "evidence_quality": round(self.evidence_quality, 4),
        }


@dataclass
class ContextBundle:
    kind: str
    objective: str
    items: list[ContextItem]
    entities: list[dict[str, Any]]
    contradictions: list[dict[str, Any]]
    missing: list[dict[str, Any]]
    omitted: dict[str, int]
    memories_used: list[str]
    assembled_at: str
    took_ms: float
    budget_tokens: int
    estimated_tokens: int
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "objective": self.objective,
            "items": [i.as_dict() for i in self.items],
            "entities": self.entities,
            "contradictions": self.contradictions,
            "missing": self.missing, "omitted": self.omitted,
            "memories_used": self.memories_used,
            "assembled_at": self.assembled_at,
            "took_ms": round(self.took_ms, 2),
            "budget_tokens": self.budget_tokens,
            "estimated_tokens": self.estimated_tokens,
            "warnings": self.warnings,
        }

    def render(self) -> str:
        """Deterministic text projection for prompt injection."""
        lines: list[str] = []
        for ent in self.entities:
            lines.append(f"[ENTITY] {ent.get('entity_id')} "
                         f"{ent.get('canonical_name')}")
        for item in self.items:
            lines.append(f"[{item.label.value}] {item.text} "
                         f"(refs: {', '.join(item.references) or 'none'})")
        for c in self.contradictions:
            lines.append(f"[CONTRADICTION] {c.get('note', '')}")
        for m in self.missing:
            lines.append(f"[MISSING] {m.get('what', '')}")
        if self.omitted:
            lines.append(f"[OMITTED] {self.omitted}")
        return "\n".join(lines)


class ContextAssemblyService:
    """Budget-aware, provenance-preserving context builder."""

    def __init__(
        self,
        store: MemoryStore,
        retrieval: MemoryRetrievalService,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        default_budget_tokens: int = DEFAULT_BUDGET_TOKENS,
    ) -> None:
        self._store = store
        self._retrieval = retrieval
        self._emit = emit or (lambda t, p: None)
        self._budget = int(default_budget_tokens)
        self._latencies: list[float] = []

    @property
    def last_latency_ms(self) -> float | None:
        return self._latencies[-1] if self._latencies else None

    # ------------------------------------------------------------------
    def assemble(
        self,
        objective: str,
        *,
        kind: ContextKind | str = ContextKind.GENERAL,
        entity_ids: Sequence[str] = (),
        budget_tokens: int | None = None,
        since: str | None = None,
        until: str | None = None,
        include_analyses: bool = True,
        as_of: str | None = None,
    ) -> ContextBundle:
        started = time.perf_counter()
        if not str(objective or "").strip():
            raise ContextAssemblyError("objective required")
        k = kind.value if isinstance(kind, ContextKind) \
            else ContextKind.coerce(str(kind)).value
        budget = max(50, int(budget_tokens or self._budget))
        budget_chars = budget * CHARS_PER_TOKEN
        warnings: list[str] = []
        omitted: dict[str, int] = {}
        memories: list[str] = []
        items: list[ContextItem] = []
        contradictions: list[dict[str, Any]] = []
        missing: list[dict[str, Any]] = []

        # 1) entities — explicit ids first, then objective resolution
        entities: list[KnowledgeEntity] = []
        seen_ent: set[str] = set()
        for eid in entity_ids:
            ent = self._store.get_entity(eid)
            if ent and ent.entity_id not in seen_ent:
                entities.append(ent)
                seen_ent.add(ent.entity_id)
        # objective keyword → entity candidates (bounded)
        for token in _tokens(objective)[:6]:
            for ent in self._retrieval._entities.search(
                    query=token, limit=5):
                if ent.entity_id not in seen_ent:
                    entities.append(ent)
                    seen_ent.add(ent.entity_id)
        ent_rows = [
            {"entity_id": e.entity_id,
             "canonical_name": e.canonical_name,
             "entity_type": e.entity_type.value,
             "country": e.country} for e in entities[:10]]
        memories.extend(e["entity_id"] for e in ent_rows)

        # 2) facts per entity (structured) + objective lexical hits
        fact_pool: dict[str, KnowledgeFact] = {}
        for ent in entities[:10]:
            for f in self._retrieval.facts_for(ent.entity_id,
                                               limit=100):
                fact_pool[f.fact_id] = f
        if not entities or not fact_pool:
            res = self._retrieval.search(
                objective, object_types=("fact", "entity", "event"),
                since=since, until=until, limit=30)
            for hit in res.items:
                if hit.object_type == "fact" and \
                        hit.object_id not in fact_pool:
                    f = self._store.get_fact(hit.object_id)
                    if f:
                        fact_pool[f.fact_id] = f

        # 3) classify facts: disputes always included; others ranked
        ranked: list[tuple[float, ContextItem]] = []
        for f in fact_pool.values():
            if f.status.value != "active" and as_of is None:
                continue
            label = label_for(f, as_of=as_of)
            ev_q = min(1.0, len(f.evidence_refs) / 3.0)
            rel = _relevance(objective, f)
            text = (f"{f.subject_id}: {f.predicate} = "
                    f"{f.object_value if f.object_value is not None else '∅'}"
                    + (f" {f.currency}" if f.currency else "")
                    + (f" [{f.valid_from} → {f.valid_to}]"
                       if f.valid_from or f.valid_to else ""))
            item = ContextItem(
                section="facts", label=label, object_type="fact",
                object_id=f.fact_id, text=text,
                references=[e.evidence_id for e in f.evidence_refs]
                + list(f.claim_refs),
                verification_state=f.verification_state,
                relevance=rel, evidence_quality=ev_q)
            if label is ContextLabel.DISPUTED_INFORMATION:
                contradictions.append({
                    "fact_id": f.fact_id,
                    "note": (f"disputed: {f.predicate} on "
                             f"{f.subject_id}"),
                    "verification_state": f.verification_state})
                items.append(item)
            else:
                ranked.append((_composite(rel, ev_q, f), item))

        # 4) events for entities
        event_items: list[tuple[float, ContextItem]] = []
        for ent in entities[:10]:
            for ev in self._retrieval.events_for(
                    ent.entity_id, since=since, until=until, limit=20):
                item = ContextItem(
                    section="events",
                    label=ContextLabel.HISTORICAL_OBSERVATION
                    if ev.occurred_at < utcnow_iso() else
                    ContextLabel.UNKNOWN,
                    object_type="event", object_id=ev.event_id,
                    text=f"{ev.occurred_at} {ev.event_type.value}: "
                         f"{ev.title}",
                    references=[e.evidence_id
                                for e in ev.evidence_refs],
                    relevance=_relevance(objective, ev.title),
                    evidence_quality=min(
                        1.0, len(ev.evidence_refs) / 2.0))
                event_items.append((_composite(
                    item.relevance, item.evidence_quality, ev), item))

        # 5) historical analyses (labelled as history, never facts)
        analysis_items: list[tuple[float, ContextItem]] = []
        if include_analyses:
            for ent in entities[:10]:
                for ana in self._retrieval._analyses.search(
                        subject_id=ent.entity_id, limit=10) \
                        if self._retrieval._analyses else []:
                    analysis_items.append((_analysis_score(ana),
                        ContextItem(
                            section="analyses",
                            label=ContextLabel.HISTORICAL_OBSERVATION,
                            object_type="analysis",
                            object_id=ana.analysis_id,
                            text=(f"[{ana.analysis_type.value}] "
                                  f"{ana.title} @ {ana.evaluated_at} "
                                  f"(methodology "
                                  f"{ana.methodology_version})"),
                            references=[e.evidence_id for e in
                                        ana.evidence_refs]
                            + list(ana.claim_refs),
                            verification_state=ana.verification_state,
                            relevance=0.5,
                            evidence_quality=min(
                                1.0, len(ana.evidence_refs) / 3.0))))

        # 6) missing-information detection (explicit, not silent)
        for ent in entities[:10]:
            facts = [f for f in fact_pool.values()
                     if f.subject_id == ent.entity_id]
            if not facts:
                missing.append({
                    "what": f"no stored facts for entity "
                            f"{ent.canonical_name}",
                    "entity_id": ent.entity_id})
            verified = [f for f in facts
                        if f.verification_state == "verified"]
            if facts and not verified:
                missing.append({
                    "what": f"no verified facts for "
                            f"{ent.canonical_name}",
                    "entity_id": ent.entity_id})

        # 7) budgeting — disputes first (reserved share), then rank
        ranked.sort(key=lambda t: (-t[0], t[1].object_id))
        event_items.sort(key=lambda t: (-t[0], t[1].object_id))
        analysis_items.sort(key=lambda t: (-t[0], t[1].object_id))

        all_disputed = items                     # already first
        remaining_budget = budget_chars
        used: list[ContextItem] = []
        dispute_chars = sum(len(i.text) for i in all_disputed)
        if dispute_chars > budget_chars * (1 - DISPUTE_RESERVE) * 0.5:
            warnings.append(
                "disputed material exceeds reserve — truncated by "
                "relevance")
        for item in all_disputed:
            if len(item.text) <= remaining_budget:
                used.append(item)
                remaining_budget -= len(item.text)
        dispute_used = len(used)
        omitted["disputed"] = max(0, len(all_disputed) - dispute_used)

        def take(pool: list[tuple[float, ContextItem]],
                 section: str) -> None:
            nonlocal remaining_budget
            got = 0
            for _, item in pool:
                if len(item.text) <= remaining_budget:
                    used.append(item)
                    remaining_budget -= len(item.text)
                    got += 1
                else:
                    omitted[section] = omitted.get(section, 0) + 1
            if got == 0 and pool:
                omitted[section] = omitted.get(section, 0) + len(pool)

        take(ranked, "facts")
        take(event_items, "events")
        take(analysis_items, "analyses")

        # 8) deduplicate by object id (keep highest relevance)
        deduped: dict[str, ContextItem] = {}
        for item in used:
            key = f"{item.object_type}:{item.object_id}"
            if key not in deduped or \
                    item.relevance > deduped[key].relevance:
                deduped[key] = item
        final_items = list(deduped.values())
        # stable order: section, then -relevance, then id
        section_order = {"facts": 0, "events": 1, "analyses": 2}
        final_items.sort(key=lambda i: (
            section_order.get(i.section, 9), -i.relevance,
            i.object_id))

        if omitted:
            warnings.append(
                "budget reached — omitted: " +
                ", ".join(f"{k}={v}" for k, v in sorted(
                    omitted.items()) if v))
        est_tokens = sum(len(i.text) for i in final_items) \
            // CHARS_PER_TOKEN
        took = (time.perf_counter() - started) * 1000
        self._latencies.append(took)
        bundle = ContextBundle(
            kind=k, objective=str(objective), items=final_items,
            entities=ent_rows, contradictions=contradictions,
            missing=missing, omitted={k: v for k, v in omitted.items()
                                      if v},
            memories_used=memories + [i.object_id
                                      for i in final_items],
            assembled_at=utcnow_iso(), took_ms=took,
            budget_tokens=budget, estimated_tokens=est_tokens,
            warnings=warnings)
        self._emit("memory.context_assembled", {
            "schema": "memory.v1", "kind": k,
            "items": len(final_items), "entities": len(ent_rows),
            "contradictions": len(contradictions),
            "omitted": bundle.omitted,
            "estimated_tokens": est_tokens,
            "took_ms": round(took, 2),
        })
        return bundle


def _tokens(text: str) -> list[str]:
    stop = {"the", "a", "an", "of", "for", "and", "or", "in", "on",
            "to", "is", "was", "what", "which", "how", "why", "when"}
    out = []
    for t in str(text).lower().split():
        t = "".join(ch for ch in t if ch.isalnum() or ch in "-_.:")
        if t and t not in stop and len(t) > 1:
            out.append(t)
    # deterministic dedup preserving order
    return list(dict.fromkeys(out))


def _relevance(objective: str, obj: Any) -> float:
    """Keyword overlap in [0, 1] — transparent, not opaque."""
    obj_tokens = set(_tokens(
        obj if isinstance(obj, str) else
        getattr(obj, "title", None) or
        getattr(obj, "predicate", None) or ""))
    if not obj_tokens:
        return 0.3
    q = set(_tokens(objective))
    if not q:
        return 0.3
    overlap = len(q & obj_tokens) / max(1, len(q))
    # substring hit also counts (entity names etc.)
    joined = " ".join(sorted(obj_tokens))
    if any(t in joined for t in q):
        overlap = max(overlap, 0.5)
    return min(1.0, overlap)


def _composite(relevance: float, evidence_q: float, obj: Any) -> float:
    vstate = getattr(obj, "verification_state", None) or ""
    v_bonus = {"verified": 0.2, "strongly_supported": 0.15,
               "supported": 0.1, "disputed": -0.1}.get(vstate, 0.0)
    return max(0.0, min(1.0, 0.5 * relevance + 0.4 * evidence_q
                        + v_bonus))


def _analysis_score(ana: KnowledgeAnalysis) -> float:
    ev = min(1.0, len(ana.evidence_refs) / 3.0)
    return 0.4 * ev + 0.3   # analyses are informative but historical
