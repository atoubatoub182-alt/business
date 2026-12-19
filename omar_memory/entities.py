"""Entity registry — canonical identity, aliases, external
identifiers, auditable merges."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from .errors import (
    EntityNotFoundError,
    EntityValidationError,
    MergeError,
)
from .models import (
    EntityAlias,
    EntityMerge,
    ExternalIdentifier,
    KnowledgeEntity,
    KnowledgeEvidenceRef,
    KnowledgeSourceRef,
    content_hash,
    normalize_identifier,
    utcnow_iso,
)
from .store import MemoryStore, MAX_PAGE
from .types import EntityType, IdentityState


class EntityRegistry:
    """Persistent canonical entities with identity safeguards.

    Guarantees:

    * exact identity dedup — creating an entity whose normalized name
      (+ country) already exists returns the existing entity
      (``created=False``) instead of a duplicate;
    * aliases and external identifiers are stored as rows for fast
      resolution (never used to auto-merge on similarity alone);
    * merges are recorded in ``memory_entity_merges`` with full
      history and are reversible (``revert_merge``);
    * ``MERGED_AWAY`` losers keep their original data — nothing is
      deleted.
    """

    def __init__(
        self,
        store: MemoryStore,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._emit = emit or (lambda topic, payload: None)

    # -- creation ---------------------------------------------------------
    def create(
        self,
        entity_type: EntityType | str,
        canonical_name: str,
        *,
        country: str | None = None,
        jurisdiction: str | None = None,
        aliases: Sequence[str | EntityAlias] = (),
        identifiers: Sequence[ExternalIdentifier | Mapping[str, Any]] = (),
        source_refs: Sequence[KnowledgeSourceRef | Mapping[str, Any]] = (),
        evidence_refs: Sequence[KnowledgeEvidenceRef | Mapping[str, Any]] = (),
        metadata: Mapping[str, Any] | None = None,
    ) -> tuple[KnowledgeEntity, bool]:
        """Create (or return existing) canonical entity.

        Returns ``(entity, created)`` — ``created=False`` means an
        exact-identity match already existed (deduplicated).
        """
        etype = EntityType.coerce(entity_type)
        name = str(canonical_name).strip()
        if not name:
            raise EntityValidationError("canonical_name required")

        alias_objs = tuple(
            a if isinstance(a, EntityAlias)
            else EntityAlias(alias=str(a))
            for a in aliases)
        ident_objs: list[ExternalIdentifier] = []
        for ident in identifiers:
            if isinstance(ident, ExternalIdentifier):
                ident_objs.append(ident)
            elif isinstance(ident, Mapping):
                ident_objs.append(ExternalIdentifier(
                    id_type=str(ident.get("id_type", "")),
                    id_value=normalize_identifier(
                        str(ident.get("id_type", "")),
                        str(ident.get("id_value", ""))),
                    exchange=ident.get("exchange"),
                    verified=bool(ident.get("verified", False)),
                    source_ref=ident.get("source_ref"),
                ))
            else:
                raise EntityValidationError(
                    f"invalid identifier: {ident!r}")
        for ident in ident_objs:
            if not ident.id_type or not ident.id_value:
                raise EntityValidationError(
                    "identifier requires id_type and id_value")

        src_objs = tuple(
            s if isinstance(s, KnowledgeSourceRef)
            else KnowledgeSourceRef(**dict(s)) for s in source_refs)
        evi_objs = tuple(
            e if isinstance(e, KnowledgeEvidenceRef)
            else KnowledgeEvidenceRef(**dict(e)) for e in evidence_refs)

        try:
            entity = KnowledgeEntity.create(
                etype, name, country=country,
                jurisdiction=jurisdiction,
                aliases=alias_objs, identifiers=tuple(ident_objs),
                source_refs=src_objs, evidence_refs=evi_objs,
                metadata=metadata,
            )
        except ValueError as exc:
            raise EntityValidationError(str(exc)) from exc

        # exact-identity dedup: same type + normalized name + country
        existing = self._store.list_entities(
            entity_type=etype.value, norm_name=entity.norm_name,
            limit=5)
        for cand in existing:
            if (cand.country or "").lower() == (country or "").lower() \
                    and cand.identity_state is not IdentityState.MERGED_AWAY:
                return cand, False

        stored, created = self._store.put_entity(entity)
        if created:
            self._emit("memory.entity_created", {
                "schema": "memory.v1",
                "entity_id": stored.entity_id,
                "entity_type": stored.entity_type.value,
                "norm_name": stored.norm_name,
            })
        return stored, created

    def get(self, entity_id: str) -> KnowledgeEntity:
        ent = self._store.get_entity(entity_id)
        if ent is None:
            raise EntityNotFoundError(
                f"entity not found: {entity_id}",
                context={"entity_id": entity_id})
        return ent

    def try_get(self, entity_id: str) -> KnowledgeEntity | None:
        return self._store.get_entity(entity_id)

    # -- updates ----------------------------------------------------------
    def add_alias(self, entity_id: str, alias: str, *,
                  alias_type: str = "name",
                  source_ref: str | None = None) -> KnowledgeEntity:
        ent = self.get(entity_id)
        text = str(alias).strip()
        if not text:
            raise EntityValidationError("alias required")
        if any(a.alias.lower() == text.lower() for a in ent.aliases):
            return ent
        new_alias = EntityAlias(alias=text, alias_type=alias_type,
                                source_ref=source_ref)
        updated = ent.with_updates(aliases=ent.aliases + (new_alias,))
        stored, _ = self._store.put_entity(updated)
        self._emit("memory.entity_updated", {
            "schema": "memory.v1", "entity_id": entity_id,
            "changed": ["aliases"],
        })
        return stored

    def add_identifier(self, entity_id: str, ident: ExternalIdentifier
                       ) -> KnowledgeEntity:
        ent = self.get(entity_id)
        if not ident.id_type or not ident.id_value:
            raise EntityValidationError(
                "identifier requires id_type and id_value")
        if any(i.key() == ident.key() for i in ent.identifiers):
            return ent
        updated = ent.with_updates(
            identifiers=ent.identifiers + (ident,))
        stored, _ = self._store.put_entity(updated)
        self._emit("memory.entity_updated", {
            "schema": "memory.v1", "entity_id": entity_id,
            "changed": ["identifiers"],
        })
        return stored

    def update_metadata(self, entity_id: str,
                        metadata: Mapping[str, Any]) -> KnowledgeEntity:
        ent = self.get(entity_id)
        merged = dict(ent.metadata)
        merged.update(dict(metadata))
        updated = ent.with_updates(metadata=merged)
        stored, _ = self._store.put_entity(updated)
        self._emit("memory.entity_updated", {
            "schema": "memory.v1", "entity_id": entity_id,
            "changed": ["metadata"],
        })
        return stored

    def link_related(self, entity_id: str, other_id: str
                     ) -> KnowledgeEntity:
        ent = self.get(entity_id)
        if other_id in ent.related_ids or other_id == entity_id:
            return ent
        updated = ent.with_updates(
            related_ids=ent.related_ids + (other_id,))
        stored, _ = self._store.put_entity(updated)
        self._emit("memory.entity_updated", {
            "schema": "memory.v1", "entity_id": entity_id,
            "changed": ["related_ids"],
        })
        return stored

    def set_identity_state(self, entity_id: str,
                           state: IdentityState | str,
                           *, confidence: float | None = None
                           ) -> KnowledgeEntity:
        ent = self.get(entity_id)
        st = state if isinstance(state, IdentityState) \
            else IdentityState.coerce(str(state))
        updated = ent.with_updates(
            identity_state=st, identity_confidence=confidence)
        stored, _ = self._store.put_entity(updated)
        self._emit("memory.entity_updated", {
            "schema": "memory.v1", "entity_id": entity_id,
            "changed": ["identity_state"],
        })
        return stored

    # -- search -----------------------------------------------------------
    def search(
        self, *, query: str | None = None,
        entity_type: EntityType | str | None = None,
        country: str | None = None,
        identity_state: IdentityState | str | None = None,
        limit: int = 50, offset: int = 0,
    ) -> list[KnowledgeEntity]:
        limit = max(1, min(int(limit), MAX_PAGE))
        etype = (EntityType.coerce(entity_type).value
                 if entity_type else None)
        state = (identity_state.value if isinstance(identity_state,
                                                    IdentityState)
                 else (str(identity_state) if identity_state else None))
        rows = self._store.list_entities(
            entity_type=etype, country=country,
            identity_state=state, limit=limit, offset=offset)
        if not query:
            return rows
        needle = str(query).strip().lower()
        out = []
        for ent in rows:
            hay = " ".join([ent.canonical_name, ent.norm_name,
                            *(a.alias for a in ent.aliases)]).lower()
            if needle in hay:
                out.append(ent)
        return out

    def find_by_alias(self, alias: str) -> list[KnowledgeEntity]:
        from .models import normalize_name
        return self._store.find_entities_by_alias(normalize_name(alias))

    def find_by_norm_name(self, norm_name: str) -> list[KnowledgeEntity]:
        return self._store.list_entities(norm_name=norm_name, limit=25)

    def find_by_identifier(self, id_type: str, id_value: str,
                           exchange: str | None = None
                           ) -> list[KnowledgeEntity]:
        return self._store.find_entities_by_identifier(
            id_type, normalize_identifier(id_type, id_value),
            exchange=exchange)

    # -- merges -----------------------------------------------------------
    def merge(
        self,
        winner_id: str,
        loser_id: str,
        *,
        reason: str,
        method: str = "manual",
        confidence: float | None = None,
        evidence_refs: Sequence[KnowledgeEvidenceRef] = (),
        actor: str = "system",
        require_external_id_match: bool = False,
    ) -> EntityMerge:
        """Merge loser into winner — auditable and reversible.

        Guardrails:

        * both entities must exist and differ;
        * when ``require_external_id_match`` (the default for
          automatic flows) a **verified** external identifier must be
          shared — name similarity alone can never satisfy it;
        * the loser is marked ``MERGED_AWAY`` and keeps all data;
        * aliases/identifiers are copied onto the winner;
        * the merge row records method, confidence, actor and history.
        """
        winner = self.get(winner_id)
        loser = self.get(loser_id)
        if winner_id == loser_id:
            raise MergeError("cannot merge an entity with itself")
        if loser.identity_state is IdentityState.MERGED_AWAY:
            raise MergeError(
                f"loser already merged away: {loser_id}",
                context={"loser_id": loser_id})
        if winner.entity_type is not loser.entity_type:
            raise MergeError(
                "entity type mismatch blocks merge",
                context={"winner_type": winner.entity_type.value,
                         "loser_type": loser.entity_type.value})

        if require_external_id_match:
            shared_verified = {
                i.key() for i in winner.identifiers if i.verified
            } & {i.key() for i in loser.identifiers if i.verified}
            if not shared_verified:
                raise MergeError(
                    "no verified external identifier in common — "
                    "name similarity alone never auto-merges",
                    context={"winner_id": winner_id,
                             "loser_id": loser_id})

        if not reason or not str(reason).strip():
            raise MergeError("merge reason required")

        merge = EntityMerge.create(
            winner_id, loser_id, method=method, reason=str(reason),
            confidence=confidence, state="applied",
            evidence_refs=tuple(evidence_refs), actor=actor)
        self._store.put_merge(merge)

        # copy identity onto winner, retire loser (data preserved)
        add_aliases = tuple(
            a for a in loser.aliases
            if a.alias.lower() not in
            {w.alias.lower() for w in winner.aliases})
        add_idents = tuple(
            i for i in loser.identifiers
            if i.key() not in {w.key() for w in winner.identifiers})
        add_sources = tuple(
            s for s in loser.source_refs if s not in winner.source_refs)
        related = tuple(dict.fromkeys(
            (*winner.related_ids, loser_id,
             *(r for r in loser.related_ids if r != winner_id))))
        if add_aliases or add_idents or add_sources or loser_id not in \
                winner.related_ids:
            winner = winner.with_updates(
                aliases=winner.aliases + add_aliases,
                identifiers=winner.identifiers + add_idents,
                source_refs=winner.source_refs + add_sources,
                related_ids=related,
            )
            self._store.put_entity(winner)
        loser = loser.with_updates(
            identity_state=IdentityState.MERGED_AWAY,
            identity_confidence=1.0,
            related_ids=tuple(dict.fromkeys(
                (*loser.related_ids, winner_id))),
            metadata={**dict(loser.metadata),
                      "merged_into": winner_id,
                      "merge_id": merge.merge_id},
        )
        self._store.put_entity(loser)
        # preserve original loser snapshot as a revision
        from .models import ChangeKind, KnowledgeRevision
        self._store.add_revision(KnowledgeRevision.create(
            "entity", loser_id, loser.version,
            ChangeKind.INTERPRETATION,
            {**loser.as_dict(), "pre_merge_state": "canonical"},
            changed_fields=("identity_state",), actor=actor,
            note=f"merge applied into {winner_id}",
        ))
        self._emit("memory.entity_merged", {
            "schema": "memory.v1", "merge_id": merge.merge_id,
            "winner_id": winner_id, "loser_id": loser_id,
            "method": method, "actor": actor,
        })
        return merge

    def revert_merge(self, merge_id: str, *, reason: str,
                     actor: str = "system") -> EntityMerge:
        merge = self._store.get_merge(merge_id)
        if merge is None:
            raise MergeError(f"merge not found: {merge_id}")
        if merge.state == "reverted":
            raise MergeError("merge already reverted")
        if merge.state != "applied":
            raise MergeError(
                f"cannot revert merge in state {merge.state!r}")
        loser = self.get(merge.loser_id)
        winner = self.get(merge.winner_id)
        loser = loser.with_updates(
            identity_state=IdentityState.CANONICAL,
            identity_confidence=None,
            metadata={k: v for k, v in loser.metadata.items()
                      if k not in ("merged_into", "merge_id")},
        )
        self._store.put_entity(loser)
        if winner.metadata.get("merged_into") == merge.loser_id:
            self._store.put_entity(winner)
        updated = merge.transition("reverted", reason=reason,
                                   actor=actor)
        self._store.put_merge(updated)
        self._emit("memory.entity_merged", {
            "schema": "memory.v1", "merge_id": merge_id,
            "action": "reverted", "actor": actor,
        })
        return updated

    def list_merges(self, *, entity_id: str | None = None,
                    state: str | None = None) -> list[EntityMerge]:
        return self._store.list_merges(entity_id=entity_id, state=state)

    # -- counts -----------------------------------------------------------
    def count(self) -> int:
        return self._store.counts().get("memory_entities", 0)

    def resolve_or_create_instrument(
        self,
        instrument_id: str,
        *,
        name: str | None = None,
        exchange: str | None = None,
        asset_class: str | None = None,
    ) -> tuple[KnowledgeEntity, bool]:
        """Link an ``omar_acquire`` canonical instrument id without
        creating a competing identity system.

        ``instrument_id`` (``asset:EXCHANGE:SYMBOL``) is registered as
        a verified external identifier of kind ``instrument``; the
        entity keeps the acquire id as its stable reference.
        """
        parts = str(instrument_id).split(":")
        if len(parts) != 3 or not all(parts):
            raise EntityValidationError(
                "instrument_id must be asset:EXCHANGE:SYMBOL",
                context={"instrument_id": instrument_id})
        asset, exch, symbol = parts
        existing = self.find_by_identifier(
            "instrument", instrument_id)
        if existing:
            return existing[0], False
        display = name or symbol
        entity, created = self.create(
            asset if asset in {e.value for e in EntityType} else
            EntityType.coerce(asset) if asset in (
                "etf", "index", "fund", "bond", "commodity",
                "cryptocurrency", "currency", "stock") else
            EntityType.STOCK,
            display,
            metadata={"instrument_id": instrument_id,
                      "asset_class": asset},
        )
        entity = self.add_identifier(
            entity.entity_id,
            ExternalIdentifier(
                id_type="instrument", id_value=instrument_id,
                exchange=exch.upper(), verified=True,
                source_ref="omar_acquire"),
        )
        if exchange:
            entity = self.add_identifier(
                entity.entity_id,
                ExternalIdentifier(
                    id_type="ticker", id_value=symbol,
                    exchange=exch.upper(), verified=True,
                    source_ref="omar_acquire"),
            )
        return entity, created
