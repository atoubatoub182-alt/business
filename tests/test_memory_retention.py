"""Retention: classes, policies, dry-run, safe execution, integrity."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_memory import RetentionClass, RetentionError


@pytest.fixture()
def env(tmp_path):
    engine, mod = make_memory_engine(tmp_path)
    ids = seed_entities(mod)
    ev = engine.get_service("evidence.registry")
    rec, _ = ev.record(
        evidence_type="regulatory_filing", source_id="sec_edgar",
        payload={"filing_id": "f-r1", "subject": ids["apple"],
                 "period": "FY2025"},
        acquired_at=ts(-30), subject=ids["apple"])
    # evidence-backed verified fact (must survive cleanup)
    mod.record_fact(ids["apple"], "financial.revenue",
                    "400000000000", data_type="decimal",
                    evidence_refs=[{"evidence_id": rec.evidence_id}],
                    verification_state="verified",
                    recorded_at=ts(-100))
    # disputed fact (must never be auto-removed)
    mod.record_fact(ids["apple"], "financial.debt", "1000000",
                    data_type="decimal",
                    evidence_refs=[{"evidence_id": "ev-d1"},
                                   {"evidence_id": "ev-d2"}],
                    verification_state="disputed",
                    recorded_at=ts(-60))
    # completed task context, expired more than the 7-day TTL ago
    expired, _ = mod.task_context.open(
        "ws-a", "temp goal", expires_at=ts(-11520))
    mod.task_context.complete_task(expired.task_id, workspace="ws-a")
    # long-lived active task context (must NOT be deleted)
    mod.task_context.open("ws-a", "ongoing goal")
    try:
        yield engine, mod, ids, rec
    finally:
        engine.stop()


class TestClasses:
    def test_classification(self, env):
        _, mod, ids, rec = env
        assert mod.retention.retention_for("entity") is \
            RetentionClass.PERMANENT
        assert mod.retention.retention_for("fact") is \
            RetentionClass.PERMANENT
        assert mod.retention.retention_for("relationship") is \
            RetentionClass.DURABLE
        assert mod.retention.retention_for("task_context") is \
            RetentionClass.EPHEMERAL
        assert mod.retention.retention_for("observation") is \
            RetentionClass.SHORT_TERM

    def test_stats(self, env):
        _, mod, ids, rec = env
        stats = mod.retention.stats()
        assert stats["total_rows"] > 0
        assert "by_class" in stats
        assert stats["counts"]["memory_facts"] == 2
        assert stats["counts"]["memory_entities"] == 3

    def test_ttls_configured(self, env):
        _, mod, ids, rec = env
        ttls = mod.retention.stats()["ttls"]
        assert ttls["ephemeral"] == 7 * 24 * 3600
        assert ttls["durable"] is None


class TestPreview:
    def test_preview_ephemeral(self, env):
        _, mod, ids, rec = env
        report = mod.preview_cleanup("ephemeral")
        assert report.mode == "dry_run"
        # one expired task context is a candidate
        eligible_ids = [a["object_id"] for a in report.actions]
        assert any(i.startswith("task-") for i in eligible_ids)

    def test_active_task_never_eligible(self, env):
        _, mod, ids, rec = env
        report = mod.preview_cleanup("ephemeral")
        active = [s for s in report.skipped
                  if "still active" in s["reason"]]
        assert active, "active task contexts must be skipped"

    def test_permanent_class_never_eligible(self, env):
        _, mod, ids, rec = env
        report = mod.preview_cleanup("permanent")
        assert report.eligible == 0
        assert report.actions == []

    def test_no_fact_or_entity_in_any_preview(self, env):
        _, mod, ids, rec = env
        for cls in ("ephemeral", "short_term", "durable",
                    "permanent"):
            report = mod.preview_cleanup(cls)
            ids_seen = [a["object_id"] for a in report.actions]
            assert not any(i.startswith(("fact-", "ent-"))
                           for i in ids_seen), cls

    def test_preview_is_dry_run_by_default(self, env):
        _, mod, ids, rec = env
        def knowledge_counts():
            c = mod.retention.stats()["counts"]
            return {k: v for k, v in c.items()
                    if k.startswith("memory_")
                    and k != "memory_cleanup_runs"}
        before = knowledge_counts()
        mod.preview_cleanup("ephemeral")
        after = knowledge_counts()
        assert before == after

    def test_execute_defaults_to_dry_run(self, env):
        _, mod, ids, rec = env
        report = mod.execute_cleanup("ephemeral")
        assert report.mode == "dry_run"
        assert report.status == "dry_run"

    def test_operations_audited(self, env):
        _, mod, ids, rec = env
        mod.preview_cleanup("ephemeral")
        ops = mod.retention.operations(limit=10)
        assert len(ops) >= 1
        assert ops[0]["mode"] == "dry_run"


class TestExecution:
    def test_execute_ephemeral_really_runs(self, env):
        _, mod, ids, rec = env
        report = mod.execute_cleanup("ephemeral", dry_run=False)
        assert report.mode == "execute"
        assert report.affected >= 1
        # exactly the completed+expired task was hard-deleted;
        # the active one was skipped
        deleted = [a for a in report.actions
                   if a["action"] == "hard_delete"]
        assert len(deleted) == 1
        skipped_active = [s for s in report.skipped
                          if "still active" in s["reason"]]
        assert len(skipped_active) == 1

    def test_execute_durable_without_gate_is_noop_safe(self, env):
        _, mod, ids, rec = env
        report = mod.execute_cleanup("durable", dry_run=False)
        # durable rows are protected → nothing destructive happens
        assert report.status in ("ok", "blocked")
        facts = mod.facts.search(limit=500)
        assert len(facts) == 2

    def test_blocked_when_integrity_fails(self, env):
        _, mod, ids, rec = env
        # inject a dangling edge
        mod.graph._store._upsert("memory_edges", "edge_id", {
            "edge_id": "gedge-" + "b" * 32,
            "from_id": ids["apple"], "to_id": "ent-" + "d" * 32,
            "rel_type": "RELATED_TO", "valid_from": None,
            "valid_to": None, "status": "active",
            "evidence_refs_json": "[]", "properties_json": "{}",
            "content_digest": "x", "created_at": ts(0),
            "namespace": "memory",
        })
        report = mod.execute_cleanup("ephemeral", dry_run=False)
        assert report.status == "blocked"
        assert report.affected == 0
        # no mutation while blocked — both task contexts intact
        ctxs = mod.retention._store.list_task_contexts(limit=10)
        assert len(ctxs) == 2

    def test_cleanup_event_emitted(self, env):
        from memory_utils import subscribe
        engine, mod, ids, rec = env
        seen = subscribe(engine, ["memory.cleanup_completed"])
        mod.execute_cleanup("ephemeral", dry_run=False)
        assert len(seen) >= 1
        assert seen[0]["schema"] == "memory.v1"


class TestEvidencePreservation:
    def test_execute_never_touches_evidence_or_disputed(self, env):
        _, mod, ids, rec = env
        mod.execute_cleanup("durable", dry_run=False)
        mod.execute_cleanup("short_term", dry_run=False)
        facts = mod.facts.search(limit=500)
        assert len(facts) == 2
        assert any(f.verification_state == "disputed"
                   for f in facts)
        assert any(f.predicate == "financial.revenue"
                   for f in facts)

    def test_history_survives_archive(self, env):
        _, mod, ids, rec = env
        target = [f for f in mod.facts.search(limit=500)
                  if f.predicate == "financial.debt"][0]
        mod.retention.archive("fact", target.fact_id)
        # archived: out of default listing
        active = mod.facts.search(limit=500)
        assert all(f.fact_id != target.fact_id for f in active)
        # history intact: still queryable by archived status
        everything = mod.facts.search(status="archived",
                                      limit=500)
        assert any(f.fact_id == target.fact_id
                   for f in everything)
        # restore round-trip
        mod.retention.restore("fact", target.fact_id)
        active2 = mod.facts.search(limit=500)
        assert any(f.fact_id == target.fact_id
                   for f in active2)


class TestArchiveRestore:
    def test_archive_emits_event(self, env):
        from memory_utils import subscribe
        engine, mod, ids, rec = env
        seen = subscribe(engine, ["memory.retention_archived"])
        target = [f for f in mod.facts.search(limit=500)
                  if f.predicate == "financial.debt"][0]
        mod.retention.archive("fact", target.fact_id)
        assert len(seen) == 1

    def test_archive_unknown_type_rejected(self, env):
        _, mod, ids, rec = env
        with pytest.raises(RetentionError):
            mod.retention.archive("widget", "w-1")

    def test_archive_missing_object_rejected(self, env):
        _, mod, ids, rec = env
        with pytest.raises(RetentionError):
            mod.retention.archive("fact", "fact-" + "0" * 32)


class TestConsolidation:
    def test_duplicate_facts_consolidated(self, env):
        _, mod, ids, rec = env
        # simulate a legacy/imported duplicate: same content, a
        # distinct row id (upstream record() is idempotent)
        import dataclasses
        from omar_memory.models import KnowledgeFact
        base = KnowledgeFact.create(
            ids["apple"], "financial.revenue", "400000000000",
            data_type="decimal", recorded_at=ts(-100))
        dup = dataclasses.replace(
            base, fact_id="fact-" + "d" * 32,
            recorded_at=ts(-90), evidence_refs=())
        mod.facts._store.put_fact(dup)
        out = mod.retention.consolidate_duplicates()
        assert out["archived_count"] >= 1
        rows = [f for f in mod.facts.search(limit=500)
                if f.predicate == "financial.revenue"]
        assert len(rows) == 1
        # evidence survived on the kept fact
        assert rows[0].evidence_refs
        # the duplicate is archived, not deleted
        everything = mod.facts.search(status="archived",
                                      limit=500)
        assert any(f.fact_id == dup.fact_id for f in everything)

    def test_no_duplicates_no_action(self, env):
        _, mod, ids, rec = env
        out = mod.retention.consolidate_duplicates()
        assert out["archived_count"] == 0
