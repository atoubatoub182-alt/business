"""Entity resolution — normalize, match, flag ambiguity, never
auto-merge on similarity alone."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .entities import EntityRegistry
from .errors import EntityAmbiguityError, EntityValidationError
from .models import (
    EntityMerge,
    KnowledgeEntity,
    normalize_identifier,
    normalize_name,
    utcnow_iso,
)
from .types import EntityType, ResolutionMethod, ResolutionState

#: token-overlap threshold for *candidate* generation only — never a
#: merge decision.
SIMILARITY_THRESHOLD = 0.85


def token_set(text: str) -> frozenset[str]:
    return frozenset(normalize_name(text).split())


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / len(a | b)


@dataclass(frozen=True)
class ResolutionCandidate:
    entity_id: str
    canonical_name: str
    entity_type: str
    method: ResolutionMethod
    confidence: float
    matched_attributes: tuple[str, ...] = ()
    conflicting_attributes: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "canonical_name": self.canonical_name,
            "entity_type": self.entity_type,
            "method": self.method.value,
            "confidence": self.confidence,
            "matched_attributes": list(self.matched_attributes),
            "conflicting_attributes": list(self.conflicting_attributes),
        }


@dataclass(frozen=True)
class ResolutionResult:
    """Reviewable outcome — candidates, conflicts, method, state."""

    state: ResolutionState
    method: ResolutionMethod
    confidence: float | None
    candidates: tuple[ResolutionCandidate, ...] = ()
    matched_attributes: tuple[str, ...] = ()
    conflicting_attributes: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    note: str = ""
    resolved_entity_id: str | None = None
    created_entity_id: str | None = None
    checked_at: str = field(default_factory=utcnow_iso)

    @property
    def is_ambiguous(self) -> bool:
        return self.state is ResolutionState.AMBIGUOUS

    @property
    def is_rejected(self) -> bool:
        return self.state is ResolutionState.REJECTED

    def as_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value, "method": self.method.value,
            "confidence": self.confidence,
            "candidates": [c.as_dict() for c in self.candidates],
            "matched_attributes": list(self.matched_attributes),
            "conflicting_attributes": list(self.conflicting_attributes),
            "evidence": list(self.evidence), "note": self.note,
            "resolved_entity_id": self.resolved_entity_id,
            "created_entity_id": self.created_entity_id,
            "checked_at": self.checked_at,
        }


class EntityResolutionService:
    """Identity resolution with explicit ambiguity handling.

    Method precedence (documented):

    1. verified external id match → RESOLVED (unique) / conflicts →
       REJECTED when identifiers disagree;
    2. exact normalized name (+ compatible type/context) → RESOLVED;
    3. alias match → RESOLVED;
    4. token similarity ≥ threshold → AMBIGUOUS candidate list —
       **never** an automatic merge;
    5. nothing → NEW (caller may create).
    """

    def __init__(
        self,
        registry: EntityRegistry,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._registry = registry
        self._emit = emit or (lambda t, p: None)
        self._ambiguities = 0

    @property
    def ambiguity_count(self) -> int:
        return self._ambiguities

    # ------------------------------------------------------------------
    def _conflicts(self, entity: KnowledgeEntity, *,
                   entity_type: EntityType | None,
                   country: str | None,
                   identifiers: Sequence[Mapping[str, Any]],
                   exchange: str | None) -> list[str]:
        conflicts: list[str] = []
        if entity_type and entity.entity_type is not entity_type:
            conflicts.append(
                f"entity_type:{entity.entity_type.value}!="
                f"{entity_type.value}")
        if country and entity.country and \
                entity.country.lower() != country.lower():
            conflicts.append(
                f"country:{entity.country}!={country}")
        for ident in identifiers:
            id_type = str(ident.get("id_type", ""))
            id_value = normalize_identifier(
                id_type, str(ident.get("id_value", "")))
            id_exch = ident.get("exchange")
            for own in entity.identifiers:
                if own.id_type.lower() != id_type.lower():
                    continue
                if own.id_value == id_value and (
                        not id_exch or not own.exchange
                        or own.exchange == id_exch):
                    break
                if own.id_value != id_value:
                    # same id kind, different value → real conflict
                    # (ticker collisions across exchanges are handled
                    # by exchange scoping above)
                    if id_type.lower() in ("ticker", "symbol") and \
                            id_exch and own.exchange and \
                            own.exchange != id_exch:
                        continue    # exchange-qualified, not a clash
                    conflicts.append(
                        f"identifier:{id_type}:"
                        f"{own.id_value}!={id_value}")
            else:
                continue
            continue
        return conflicts

    def _candidates_for(
        self,
        name: str,
        *,
        entity_type: EntityType | None,
        country: str | None,
        identifiers: Sequence[Mapping[str, Any]],
        exchange: str | None,
    ) -> tuple[list[ResolutionCandidate], list[str], list[str]]:
        matched: list[str] = []
        conflicts: list[str] = []
        found: dict[str, ResolutionCandidate] = {}

        def add(ent: KnowledgeEntity, method: ResolutionMethod,
                conf: float, attrs: Sequence[str]) -> None:
            if ent.identity_state.value == "merged_away":
                return
            cur = found.get(ent.entity_id)
            if cur and cur.confidence >= conf:
                return
            found[ent.entity_id] = ResolutionCandidate(
                entity_id=ent.entity_id,
                canonical_name=ent.canonical_name,
                entity_type=ent.entity_type.value,
                method=method, confidence=conf,
                matched_attributes=tuple(attrs),
            )

        # 1) verified external identifiers — strongest signal
        for ident in identifiers:
            id_type = str(ident.get("id_type", ""))
            id_value = normalize_identifier(
                id_type, str(ident.get("id_value", "")))
            id_exch = ident.get("exchange")
            for ent in self._registry.find_by_identifier(
                    id_type, id_value,
                    exchange=str(id_exch) if id_exch else None):
                method = (ResolutionMethod.VERIFIED_EXTERNAL_ID
                          if ident.get("verified")
                          else ResolutionMethod.EXTERNAL_ID_CANDIDATE)
                conf = 1.0 if ident.get("verified") else 0.7
                add(ent, method, conf, [f"identifier:{id_type}"])
                matched.append(f"identifier:{id_type}")

        # 2) exact normalized name (direct filter — substring search
        #    would miss queries longer than the stored name)
        norm = normalize_name(name)
        for ent in self._registry.find_by_alias(norm):
            add(ent, ResolutionMethod.ALIAS, 0.95, ["alias"])
            matched.append("alias")
        for ent in self._registry.find_by_norm_name(norm):
            add(ent, ResolutionMethod.EXACT_NAME, 0.99,
                ["norm_name"])
            matched.append("norm_name")
        # 3) token-similarity candidates (first-token prefilter)
        probe = (norm.split() or [""])[0]
        if probe:
            for ent in self._registry.search(query=probe, limit=25):
                if ent.norm_name == norm:
                    continue
                if entity_type and ent.entity_type is not entity_type:
                    continue
                sim = jaccard(token_set(ent.canonical_name),
                              token_set(name))
                if sim >= SIMILARITY_THRESHOLD:
                    add(ent, ResolutionMethod.TOKEN_SIMILARITY, sim,
                        [f"token_similarity:{sim:.2f}"])

        # 3) alias fuzzy (same threshold, candidate only)
        if not found:
            for alias_norm in {norm}:
                for ent in self._registry.find_by_alias(alias_norm):
                    add(ent, ResolutionMethod.ALIAS, 0.9, ["alias"])

        cands = sorted(found.values(),
                       key=lambda c: (-c.confidence, c.entity_id))
        for cand in cands:
            ent = self._registry.get(cand.entity_id)
            extra = self._conflicts(
                ent, entity_type=entity_type, country=country,
                identifiers=identifiers, exchange=exchange)
            if extra:
                conflicts.extend(extra)
        return cands, matched, conflicts

    # ------------------------------------------------------------------
    def resolve(
        self,
        name: str,
        *,
        entity_type: EntityType | str | None = None,
        country: str | None = None,
        identifiers: Sequence[Mapping[str, Any]] = (),
        exchange: str | None = None,
        create_if_missing: bool = False,
        evidence: Sequence[str] = (),
    ) -> ResolutionResult:
        """Resolve ``name`` (+ identifiers) to a canonical entity.

        Never merges. Ambiguity is a first-class outcome: the caller
        receives candidates and can decide (``decide``).
        """
        if not str(name).strip():
            raise EntityValidationError("resolution name required")
        etype = EntityType.coerce(entity_type) if entity_type else None
        cands, matched, conflicts = self._candidates_for(
            name, entity_type=etype, country=country,
            identifiers=identifiers, exchange=exchange)

        if conflicts:
            self._ambiguities += 1
            return ResolutionResult(
                state=ResolutionState.REJECTED,
                method=(cands[0].method if cands
                        else ResolutionMethod.NONE),
                confidence=0.0, candidates=tuple(cands),
                matched_attributes=tuple(dict.fromkeys(matched)),
                conflicting_attributes=tuple(dict.fromkeys(conflicts)),
                evidence=tuple(evidence),
                note="conflicting attributes block automatic "
                     "resolution",
            )

        exact = [c for c in cands if c.method in (
            ResolutionMethod.VERIFIED_EXTERNAL_ID,
            ResolutionMethod.EXACT_NAME, ResolutionMethod.ALIAS)
            and c.confidence >= 0.9]
        if len(exact) == 1:
            return ResolutionResult(
                state=ResolutionState.RESOLVED,
                method=exact[0].method, confidence=exact[0].confidence,
                candidates=tuple(cands),
                matched_attributes=tuple(dict.fromkeys(matched)),
                evidence=tuple(evidence),
                resolved_entity_id=exact[0].entity_id,
                note="unique high-confidence match",
            )
        if len(exact) > 1:
            self._ambiguities += 1
            return ResolutionResult(
                state=ResolutionState.AMBIGUOUS,
                method=ResolutionMethod.NONE, confidence=None,
                candidates=tuple(cands),
                matched_attributes=tuple(dict.fromkeys(matched)),
                evidence=tuple(evidence),
                note="multiple exact matches — manual review required",
            )
        if cands:
            self._ambiguities += 1
            return ResolutionResult(
                state=ResolutionState.AMBIGUOUS,
                method=cands[0].method, confidence=cands[0].confidence,
                candidates=tuple(cands),
                matched_attributes=tuple(dict.fromkeys(matched)),
                evidence=tuple(evidence),
                note="only probabilistic candidates — never "
                     "auto-merged on name similarity",
            )
        if create_if_missing:
            if etype is None:
                raise EntityValidationError(
                    "entity_type required to create a new entity")
            entity, created = self._registry.create(
                etype, name, country=country)
            return ResolutionResult(
                state=ResolutionState.NEW if created
                else ResolutionState.RESOLVED,
                method=ResolutionMethod.NONE,
                confidence=1.0 if created else 0.99,
                created_entity_id=entity.entity_id,
                resolved_entity_id=entity.entity_id,
                evidence=tuple(evidence),
                note="no match — entity created" if created else
                     "exact identity deduplicated to existing entity",
            )
        return ResolutionResult(
            state=ResolutionState.UNRESOLVED,
            method=ResolutionMethod.NONE, confidence=None,
            evidence=tuple(evidence),
            note="no candidate found",
        )

    def check_duplicate(self, entity_a: str, entity_b: str
                        ) -> dict[str, Any]:
        """Assess whether two existing entities are possible duplicates
        (review input — never auto-merges)."""
        a = self._registry.get(entity_a)
        b = self._registry.get(entity_b)
        matched: list[str] = []
        conflicting: list[str] = []
        if a.entity_type == b.entity_type:
            matched.append("entity_type")
        else:
            conflicting.append("entity_type")
        if a.norm_name == b.norm_name:
            matched.append("norm_name")
        elif jaccard(token_set(a.canonical_name),
                     token_set(b.canonical_name)) >= SIMILARITY_THRESHOLD:
            matched.append("token_similarity")
        if a.country and b.country:
            (matched if a.country.lower() == b.country.lower()
             else conflicting).append("country")
        a_ids = {i.key() for i in a.identifiers}
        b_ids = {i.key() for i in b.identifiers}
        shared = a_ids & b_ids
        if shared:
            matched.append(f"identifiers:{len(shared)}")
        # different values of the same identifier kind conflict
        a_vals = {(i.id_type, i.id_value) for i in a.identifiers}
        b_vals = {(i.id_type, i.id_value) for i in b.identifiers}
        for kind_a, val_a in a_vals:
            for kind_b, val_b in b_vals:
                if kind_a == kind_b and val_a != val_b \
                        and kind_a.lower() not in ("ticker", "symbol"):
                    conflicting.append(f"identifier:{kind_a}")
                    break
        state = (ResolutionState.AMBIGUOUS
                 if matched and not conflicting
                 else (ResolutionState.REJECTED if conflicting
                       else ResolutionState.UNRESOLVED))
        return {
            "entity_a": entity_a, "entity_b": entity_b,
            "state": state.value,
            "matched_attributes": matched,
            "conflicting_attributes": conflicting,
            "similarity": jaccard(token_set(a.canonical_name),
                                  token_set(b.canonical_name)),
            "note": "review required — no automatic merge",
        }

    def decide(
        self,
        result: ResolutionResult,
        *,
        actor: str = "reviewer",
        decision: str = "resolve",
        entity_id: str | None = None,
        merge_into: str | None = None,
        reason: str = "",
    ) -> EntityMerge | str:
        """Apply a human decision to an ambiguous result.

        ``decision='resolve'`` binds the chosen candidate;
        ``decision='reject'`` records the rejection. Returns the merge
        record when ``merge_into`` is supplied (still subject to the
        registry's verified-external-id guard when
        ``require_external_id_match=True``).
        """
        if decision == "reject":
            self._emit("memory.entity_updated", {
                "schema": "memory.v1",
                "action": "resolution_rejected",
                "state": result.state.value,
                "note": str(reason)[:200],
            })
            return ResolutionState.REJECTED.value
        chosen = entity_id or result.resolved_entity_id
        if not chosen:
            raise EntityAmbiguityError(
                "decision=resolve requires a chosen entity_id",
                context={"candidates": len(result.candidates)})
        self._registry.get(chosen)   # must exist
        if merge_into:
            return self._registry.merge(
                merge_into, chosen, reason=reason or "reviewed merge",
                method=ResolutionMethod.MANUAL.value, actor=actor)
        return chosen

    def stats(self) -> dict[str, Any]:
        return {"ambiguities_detected": self._ambiguities,
                "checked_at": utcnow_iso()}
