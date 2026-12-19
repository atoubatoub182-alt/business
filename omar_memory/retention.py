"""Retention, archival and safe cleanup.

Retention classes (configurable):

| class        | examples                          | default action |
|--------------|-----------------------------------|----------------|
| ephemeral    | task context                      | hard delete after expiry |
| short_term   | operational observations          | archive after TTL |
| durable      | market observations, analyses     | archive (row kept) |
| permanent    | entity identity, evidence-linked facts, historical statements | never removed |

Non-negotiables:

* evidence references are never deleted;
* historical financial facts are never erased because newer data
  exists (supersession ≠ deletion);
* disputed knowledge is never auto-removed;
* cleanup cannot break graph integrity (checked after every run);
* destructive runs require ``dry_run=False`` explicitly and are
  audited in ``memory_cleanup_runs``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .errors import RetentionError
from .models import utcnow_iso
from .store import MemoryStore
from .types import KnowledgeStatus, RetentionClass

#: documented default retention per record class
DEFAULT_RETENTION: dict[str, RetentionClass] = {
    "entity": RetentionClass.PERMANENT,
    "fact": RetentionClass.PERMANENT,
    "relationship": RetentionClass.DURABLE,
    "event": RetentionClass.DURABLE,
    "analysis": RetentionClass.DURABLE,
    "observation": RetentionClass.SHORT_TERM,
    "task_context": RetentionClass.EPHEMERAL,
    "search_doc": RetentionClass.DURABLE,
}

#: TTL (seconds) for classes that expire — None = no expiry
DEFAULT_TTLS: dict[str, int | None] = {
    "ephemeral": 7 * 24 * 3600,        # 7 days after completion
    "short_term": 180 * 24 * 3600,     # 6 months
    "durable": None,                   # archive, never auto-delete
    "permanent": None,
}


@dataclass
class CleanupReport:
    mode: str                      # dry_run | execute
    retention_class: str
    eligible: int
    affected: int
    skipped: list[dict[str, Any]] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    integrity: dict[str, Any] = field(default_factory=dict)
    started_at: str = field(default_factory=utcnow_iso)
    finished_at: str | None = None
    run_id: str = ""
    status: str = "ok"

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "mode": self.mode,
            "retention_class": self.retention_class,
            "eligible": self.eligible, "affected": self.affected,
            "skipped": self.skipped[:50], "actions": self.actions[:50],
            "integrity": self.integrity, "started_at": self.started_at,
            "finished_at": self.finished_at, "status": self.status,
        }


class RetentionService:
    """Configurable memory lifecycle with dry-run previews."""

    def __init__(
        self,
        store: MemoryStore,
        graph: Any | None = None,
        *,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        ttls: Mapping[str, int | None] | None = None,
    ) -> None:
        self._store = store
        self._graph = graph
        self._emit = emit or (lambda t, p: None)
        self._ttls = dict(DEFAULT_TTLS)
        if ttls:
            self._ttls.update(dict(ttls))

    def retention_for(self, record_class: str) -> RetentionClass:
        return DEFAULT_RETENTION.get(str(record_class).lower(),
                                     RetentionClass.DURABLE)

    def stats(self) -> dict[str, Any]:
        counts = self._store.counts()
        by_class: dict[str, int] = {}
        for table, n in counts.items():
            cls = DEFAULT_RETENTION.get(
                table.replace("memory_", "", 1),
                RetentionClass.DURABLE)
            by_class[cls.value] = by_class.get(cls.value, 0) + int(n)
        return {
            "counts": counts,
            "by_class": by_class,
            "total_rows": sum(int(v) for v in counts.values()),
            "ttls": dict(self._ttls),
            "runs": counts.get("memory_cleanup_runs", 0),
        }

    def operations(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Audited cleanup history (persisted run reports)."""
        return self._store.list_cleanup_runs(limit=limit)

    def archive(self, object_type: str, object_id: str) -> None:
        """Logical archival — row preserved, status ARCHIVED."""
        otype = str(object_type).lower()
        if otype == "fact":
            f = self._store.get_fact(object_id)
            if f is None:
                raise RetentionError("fact not found",
                                     context={"object_id": object_id})
            import dataclasses
            self._store.put_fact(dataclasses.replace(
                f, status=KnowledgeStatus.ARCHIVED,
                version=f.version + 1))
            self._store.index_document("fact", f.fact_id,
                                       f.predicate, "archived")
        elif otype == "event":
            self._archive_event(object_id)
        elif otype == "analysis":
            self._archive_analysis(object_id)
        else:
            raise RetentionError(
                f"archive not supported for {otype!r}",
                context={"object_type": otype})
        self._emit("memory.retention_archived", {
            "schema": "memory.v1", "object_type": otype,
            "object_id": object_id})

    def restore(self, object_type: str, object_id: str) -> None:
        """Undo a logical archival (row was never deleted)."""
        otype = str(object_type).lower()
        if otype == "fact":
            f = self._store.get_fact(object_id)
            if f is None:
                raise RetentionError("fact not found",
                                     context={"object_id": object_id})
            import dataclasses
            self._store.put_fact(dataclasses.replace(
                f, status=KnowledgeStatus.ACTIVE,
                version=f.version + 1))
            self._store.index_document("fact", f.fact_id,
                                       f.predicate, "active")
        elif otype in ("event", "analysis"):
            repo = self._store._repo(
                "memory_events" if otype == "event"
                else "memory_analyses")
            from omar_data.types import FilterSpec
            row = repo.get(object_id)
            if row is None:
                raise RetentionError(
                    f"{otype} not found",
                    context={"object_id": object_id})
            row["status"] = KnowledgeStatus.ACTIVE.value
            row["version"] = int(row.get("version", 1)) + 1
            repo.put(object_id, row, conflict="replace")
        else:
            raise RetentionError(
                f"restore not supported for {otype!r}",
                context={"object_type": otype})

    def consolidate_duplicates(self) -> dict[str, Any]:
        """Merge duplicate facts, keeping the evidence-linked one.

        Evidence references survive on the kept fact; duplicates are
        archived (never deleted) so audit history stays intact.
        """
        rows = self._store.list_facts(status=None, limit=500)
        groups: dict[tuple, list[Any]] = {}
        for f in rows:
            if f.status is KnowledgeStatus.ARCHIVED:
                continue
            key = (f.subject_id, f.predicate,
                   str(f.object_value), f.units, f.currency,
                   f.valid_from, f.valid_to)
            groups.setdefault(key, []).append(f)
        kept = 0
        archived: list[str] = []
        for _key, members in groups.items():
            if len(members) < 2:
                kept += 1 if members else 0
                continue
            members.sort(key=lambda f: (
                -len(f.evidence_refs), f.recorded_at, f.fact_id))
            winner = members[0]
            kept += 1
            for loser in members[1:]:
                import dataclasses
                self._store.put_fact(dataclasses.replace(
                    loser, status=KnowledgeStatus.ARCHIVED,
                    version=loser.version + 1))
                archived.append(loser.fact_id)
        return {"kept": kept, "archived": archived,
                "archived_count": len(archived)}

    # ------------------------------------------------------------------
    def _candidates(self, retention_class: RetentionClass
                    ) -> list[dict[str, Any]]:
        """Rows eligible for this class (bounded scan)."""
        out: list[dict[str, Any]] = []
        if retention_class is RetentionClass.EPHEMERAL:
            for ctx in self._store.list_task_contexts(limit=500):
                out.append({
                    "object_type": "task_context",
                    "object_id": ctx.task_id,
                    "state": ctx.state,
                    "updated_at": ctx.updated_at,
                    "expires_at": ctx.expires_at,
                    "has_evidence": False,
                    "disputed": False,
                })
        elif retention_class is RetentionClass.SHORT_TERM:
            for obs in self._store.list_observations(limit=500):
                out.append({
                    "object_type": "observation",
                    "object_id": obs.observation_id,
                    "observed_at": obs.observed_at,
                    "has_evidence": bool(obs.evidence_refs),
                    "disputed": False,
                })
        elif retention_class is RetentionClass.DURABLE:
            for ev in self._store.list_events(limit=500):
                out.append({
                    "object_type": "event", "object_id": ev.event_id,
                    "recorded_at": ev.recorded_at,
                    "has_evidence": bool(ev.evidence_refs),
                    "disputed": False,
                })
            for ana in self._store.list_analyses(limit=500):
                out.append({
                    "object_type": "analysis",
                    "object_id": ana.analysis_id,
                    "recorded_at": ana.evaluated_at,
                    "has_evidence": bool(ana.evidence_refs),
                    "disputed": False,
                })
        else:  # PERMANENT — nothing is eligible by default
            return []
        return out

    @staticmethod
    def _eligible(row: dict[str, Any], ttl: int | None,
                  now_ts: int) -> tuple[bool, str]:
        if row.get("disputed"):
            return False, "disputed knowledge never auto-removed"
        if row.get("has_evidence"):
            return False, "evidence-linked record preserved"
        if ttl is None:
            return False, "no TTL configured for this class"
        stamp = (row.get("expires_at") or row.get("updated_at")
                 or row.get("observed_at") or row.get("recorded_at"))
        if not stamp:
            return False, "no timestamp"
        try:
            from datetime import datetime
            ts = datetime.fromisoformat(str(stamp)).timestamp()
        except ValueError:
            return False, "unparseable timestamp"
        age = now_ts - ts
        if str(row.get("state", "")) == "active" and \
                row.get("object_type") == "task_context":
            return False, "task still active"
        if age >= ttl:
            return True, f"age {int(age)}s ≥ ttl {ttl}s"
        return False, f"age {int(age)}s < ttl {ttl}s"

    # ------------------------------------------------------------------
    def preview_cleanup(
        self,
        retention_class: RetentionClass | str,
        *,
        limit: int = 500,
    ) -> CleanupReport:
        """Dry-run report — what *would* happen (default mode)."""
        rc = (retention_class if isinstance(retention_class,
                                            RetentionClass)
              else RetentionClass.coerce(str(retention_class)))
        ttl = self._ttls.get(rc.value)
        import time
        now = int(time.time())
        rows = self._candidates(rc)[:limit]
        report = CleanupReport(
            mode="dry_run", retention_class=rc.value,
            eligible=0, affected=0,
            run_id="cleanup-" + str(int(now * 1000)))
        import time as _t
        for row in rows:
            ok, reason = self._eligible(row, ttl, now)
            if ok:
                report.eligible += 1
                report.actions.append({
                    "object_type": row["object_type"],
                    "object_id": row["object_id"],
                    "action": ("hard_delete" if rc is
                               RetentionClass.EPHEMERAL
                               else "archive"),
                    "reason": reason})
            else:
                report.skipped.append({
                    "object_type": row["object_type"],
                    "object_id": row["object_id"],
                    "reason": reason})
        report.finished_at = utcnow_iso()
        self._persist(report, "system")
        return report

    def execute_cleanup(
        self,
        retention_class: RetentionClass | str,
        *,
        dry_run: bool = True,
        actor: str = "system",
        limit: int = 500,
    ) -> CleanupReport:
        """Execute cleanup — destructive only when
        ``dry_run=False``; every run is audited."""
        preview = self.preview_cleanup(retention_class, limit=limit)
        report = CleanupReport(
            mode="dry_run" if dry_run else "execute",
            retention_class=preview.retention_class,
            eligible=preview.eligible, affected=0,
            skipped=preview.skipped, actions=[],
            started_at=preview.started_at,
            run_id=preview.run_id)
        if dry_run:
            report.actions = preview.actions
            report.finished_at = utcnow_iso()
            report.status = "dry_run"
            self._persist(report, actor)
            return report

        rc = RetentionClass.coerce(preview.retention_class)
        # integrity gate BEFORE any destructive action
        if self._graph is not None:
            try:
                g = self._graph.integrity_check()
                report.integrity = dict(g)
            except Exception as exc:  # noqa: BLE001
                report.integrity = {"ok": False,
                                    "error": str(exc)[:200]}
            if not report.integrity.get("ok", True):
                report.status = "blocked"
                report.actions = []
                report.finished_at = utcnow_iso()
                self._persist(report, actor)
                self._emit("memory.cleanup_completed", {
                    "schema": "memory.v1",
                    "run_id": report.run_id,
                    "mode": report.mode,
                    "class": report.retention_class,
                    "eligible": report.eligible,
                    "affected": 0,
                    "status": "blocked",
                })
                return report
        for action in preview.actions:
            otype = action["object_type"]
            oid = action["object_id"]
            try:
                if otype == "task_context" and \
                        rc is RetentionClass.EPHEMERAL:
                    self._hard_delete_task(oid)
                elif otype == "observation":
                    self._archive_observation(oid)
                elif otype == "event":
                    self._archive_event(oid)
                elif otype == "analysis":
                    self._archive_analysis(oid)
                else:
                    report.skipped.append({
                        "object_type": otype, "object_id": oid,
                        "reason": "no safe action for type"})
                    continue
                report.affected += 1
                report.actions.append(action)
            except Exception as exc:  # noqa: BLE001 — per-row safety
                report.skipped.append({
                    "object_type": otype, "object_id": oid,
                    "reason": f"{type(exc).__name__}: {exc}"[:300]})

        # integrity gate — cleanup must not break the graph
        if self._graph is not None:
            try:
                report.integrity = self._graph.integrity_check()
            except Exception as exc:  # noqa: BLE001
                report.integrity = {"ok": False,
                                    "error": str(exc)[:200]}
            if not report.integrity.get("ok", False):
                report.status = "integrity_error"
                self._emit("memory.integrity_error", {
                    "schema": "memory.v1",
                    "run_id": report.run_id,
                    "detail": {k: v for k, v in
                               report.integrity.items()},
                })
        report.finished_at = utcnow_iso()
        self._persist(report, actor)
        self._emit("memory.cleanup_completed", {
            "schema": "memory.v1", "run_id": report.run_id,
            "mode": report.mode, "class": report.retention_class,
            "eligible": report.eligible, "affected": report.affected,
            "status": report.status,
        })
        return report

    # -- safe actions ----------------------------------------------------
    def _hard_delete_task(self, task_id: str) -> None:
        from omar_data.types import FilterSpec
        repo = self._store._repo("memory_task_context")
        row = repo.get(task_id)
        if row is None:
            return
        if row.get("state") == "active":
            raise RetentionError("active task context not deleted")
        repo.delete(task_id, force=True)

    def _archive_observation(self, observation_id: str) -> None:
        obs = self._store.get_observation(observation_id)
        if obs is None:
            return
        if obs.evidence_refs:
            raise RetentionError("evidence-linked observation kept")
        # logical archival: metadata flag (row preserved)
        import dataclasses
        self._store.put_observation(dataclasses.replace(
            obs, metadata={**dict(obs.metadata),
                           "archived_at": utcnow_iso()}))

    def _archive_event(self, event_id: str) -> None:
        ev = self._store.get_event(event_id)
        if ev is None:
            return
        if ev.evidence_refs:
            raise RetentionError("evidence-linked event kept")
        import dataclasses
        self._store.put_event(dataclasses.replace(
            ev, status=KnowledgeStatus.ARCHIVED,
            version=ev.version + 1))
        self._store.index_document("event", ev.event_id, ev.title,
                                   "archived")

    def _archive_analysis(self, analysis_id: str) -> None:
        ana = self._store.get_analysis(analysis_id)
        if ana is None:
            return
        if ana.evidence_refs:
            raise RetentionError("evidence-linked analysis kept")
        import dataclasses
        self._store.put_analysis(dataclasses.replace(
            ana, status=KnowledgeStatus.ARCHIVED,
            version=ana.version + 1))

    def _persist(self, report: CleanupReport, actor: str) -> None:
        try:
            self._store.put_cleanup_run({
                "run_id": report.run_id, "mode": report.mode,
                "retention_class": report.retention_class,
                "status": report.status, "eligible": report.eligible,
                "affected": report.affected,
                "started_at": report.started_at,
                "finished_at": report.finished_at,
                "report_json": self._store._j(report.as_dict()),
                "namespace": self._store.namespace,
            })
        except Exception:  # noqa: BLE001 — audit best-effort
            pass
