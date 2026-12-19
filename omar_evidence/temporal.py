"""Temporal truth: as-of queries, snapshots, revision chains and
look-ahead-free historical assessment.

The system distinguishes when something happened, when it was
published, when *we* acquired it, when it was revised, and when a
conclusion was valid — historical analysis never sees the future.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

from omar_data.versioning import content_hash

from .evidence import EvidenceRegistry
from .models import EvidenceRecord, iso, now_utc, parse_timestamp
from .store import EvidenceStore
from .types import EvidenceQueryMode, RelationshipType

__all__ = ["TemporalEvidenceService"]


class TemporalEvidenceService:
    """As-of evidence access with explicit availability semantics."""

    def __init__(
        self,
        store: EvidenceStore,
        evidence: EvidenceRegistry,
        *,
        clock: Callable[[], datetime] = now_utc,
        max_depth: int = 8,
    ) -> None:
        self._store = store
        self._evidence = evidence
        self._clock = clock
        self._max_depth = max(1, int(max_depth))
        self._verifier: Any | None = None

    def bind_verifier(self, verifier: Any) -> None:
        self._verifier = verifier

    # -- as-of queries -----------------------------------------------------
    def as_of(
        self,
        at: datetime | str,
        *,
        mode: EvidenceQueryMode | str = EvidenceQueryMode.PUBLISHED_BY,
        evidence_type: str | None = None,
        instrument_id: str | None = None,
        source_id: str | None = None,
        limit: int = 500,
    ) -> list[EvidenceRecord]:
        """Evidence visible at a historical instant.

        ``PUBLISHED_BY`` — public knowledge at ``at`` (published_at ≤ at).
        ``POSSESSED_BY`` — what the system *held* at ``at``
        (acquired_at ≤ at; optionally also published by then).
        Look-ahead is structurally impossible: both cutoffs are applied
        as query filters, not post-hoc reasoning.
        """
        when = parse_timestamp(at, field_name="at")
        mode = (mode if isinstance(mode, EvidenceQueryMode)
                else EvidenceQueryMode(str(mode)))
        if mode is EvidenceQueryMode.PUBLISHED_BY:
            return self._store.query_evidence(
                evidence_type=evidence_type,
                source_id=source_id,
                instrument_id=instrument_id,
                published_before=when,
                limit=limit,
            )
        return self._store.query_evidence(
            evidence_type=evidence_type,
            source_id=source_id,
            instrument_id=instrument_id,
            acquired_before=when,
            limit=limit,
        )

    # -- snapshots ---------------------------------------------------------
    def snapshot(
        self,
        subject: str,
        at: datetime | str,
        *,
        mode: EvidenceQueryMode | str = EvidenceQueryMode.PUBLISHED_BY,
        evidence_ids: list[str] | None = None,
        instrument_id: str | None = None,
    ) -> dict[str, Any]:
        """Reproducible evidence snapshot for ``subject`` at ``at``."""
        when = parse_timestamp(at, field_name="at")
        mode_e = (mode if isinstance(mode, EvidenceQueryMode)
                  else EvidenceQueryMode(str(mode)))
        if evidence_ids is None:
            records = self.as_of(
                when, mode=mode_e,
                instrument_id=instrument_id or (
                    subject if subject.startswith(("equity:", "crypto:",
                                                   "fx:", "index:"))
                    else None),
                limit=500)
            ids = sorted(r.evidence_id for r in records)
        else:
            ids = sorted(set(evidence_ids))
        digest = content_hash({"subject": subject, "at": iso(when),
                               "mode": mode_e.value, "ids": ids})
        snapshot_id = self._store.put_snapshot(
            subject, iso(when) or "", mode_e.value, ids, digest)
        return {
            "snapshot_id": snapshot_id,
            "subject": subject,
            "as_of": iso(when),
            "mode": mode_e.value,
            "evidence_ids": ids,
            "digest": digest,
        }

    def get_snapshot(self, snapshot_id: str) -> dict[str, Any] | None:
        return self._store.get_snapshot(snapshot_id)

    # -- revisions ---------------------------------------------------------
    def revisions(self, evidence_id: str) -> list[dict[str, Any]]:
        """Append-only revision history (old values never overwritten)."""
        return self._store.revisions("evidence", evidence_id)

    def revision_chain(self, evidence_id: str) -> dict[str, Any]:
        """Current record + ordered revisions + parent links."""
        record = self._evidence.try_get(evidence_id)
        revs = self.revisions(evidence_id)
        chain = [evidence_id]
        seen = {evidence_id}
        # walk REVISES edges backwards (newest → oldest)
        node = evidence_id
        for _ in range(self._max_depth):
            parents = [
                e.from_id for e in self._store.edges_for(
                    node, rel_type=RelationshipType.REVISES.value,
                    outbound=False, inbound=True)
                if e.from_id not in seen
            ]
            if not parents:
                break
            node = parents[0]
            seen.add(node)
            chain.append(node)
        return {
            "evidence_id": evidence_id,
            "exists": record is not None,
            "current_version": record.version if record else None,
            "parent_ids": list(record.parent_ids) if record else [],
            "revisions": revs,
            "walk": list(reversed(chain)),
        }

    # -- historical assessment ---------------------------------------------
    def historical_assess(
        self, claim: Any, at: datetime | str, **kwargs: Any
    ) -> Any:
        """Verify a claim using ONLY evidence available at ``at``.

        The verifier applies the same look-ahead filters at ``as_of``,
        so later publications cannot influence the historical answer.
        """
        if self._verifier is None:
            raise RuntimeError(
                "temporal service not bound to a verifier "
                "(module wiring incomplete)")
        return self._verifier.verify(claim, as_of=at, **kwargs)

    # -- diffing -----------------------------------------------------------
    def changes_between(
        self, subject: str, t1: datetime | str, t2: datetime | str,
        *, instrument_id: str | None = None,
    ) -> dict[str, Any]:
        """What changed between two instants (added/removed/changed)."""
        s1 = self.snapshot(subject, t1, instrument_id=instrument_id)
        s2 = self.snapshot(subject, t2, instrument_id=instrument_id)
        a, b = set(s1["evidence_ids"]), set(s2["evidence_ids"])
        added = sorted(b - a)
        removed = sorted(a - b)
        # content changes among surviving ids
        changed: list[dict[str, Any]] = []
        common = sorted(a & b)
        digests: dict[str, str | None] = {}
        for eid in common:
            rec = self._evidence.try_get(eid)
            digests[eid] = rec.content_digest if rec else None
        # compare digests against earlier snapshot isn't stored per-id;
        # report current digest set for transparency
        for eid in common:
            changed.append({"evidence_id": eid,
                            "current_digest": digests[eid]})
        return {
            "subject": subject,
            "from": s1["as_of"],
            "to": s2["as_of"],
            "added": added,
            "removed": removed,
            "surviving": changed,
            "note": ("added/removed are id-set differences between the "
                     "two as-of snapshots; surviving entries expose "
                     "their current content digest"),
        }
