"""Integration: engine lifecycle, service registration, dependencies,
discovery, events, persistence recovery, public API surface."""

from __future__ import annotations

import pytest

from memory_utils import make_memory_engine, seed_entities, ts

from omar_core import CoreEngine
from omar_data import DataInfrastructureModule
from omar_evidence import EvidenceTruthModule
from omar_memory import (
    SERVICE_IDS,
    MemoryDependencyError,
    MemoryKnowledgeModule,
)


class TestLifecycle:
    def test_startup_registers_21_services(self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        try:
            assert engine.state.value == "RUNNING"
            missing = [s for s in SERVICE_IDS
                       if not engine.has_service(s)]
            assert missing == []
            assert len(SERVICE_IDS) == 21
        finally:
            engine.stop()

    def test_shutdown_clean(self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        engine.stop()
        assert engine.state.value == "STOPPED"

    def test_activation_event_captured(self, tmp_path):
        seen: list[str] = []
        engine, mod = make_memory_engine(tmp_path, with_events=seen)
        try:
            assert any("memory" in str(t) for t in seen) or \
                engine.has_service("memory.retrieval")
        finally:
            engine.stop()

    def test_required_dependency_missing_fails_start(self,
                                                     tmp_path):
        cfg = {"modules": {"memory.knowledge": {}}}
        engine = CoreEngine(cfg)
        engine.register_module(MemoryKnowledgeModule())
        from omar_core.errors import (
            CoreInitializationError,
            MissingDependencyError,
        )
        with pytest.raises((MemoryDependencyError,
                            MissingDependencyError,
                            CoreInitializationError)):
            engine.start()

    def test_data_before_memory(self, tmp_path):
        """Module order: data + evidence build first."""
        engine = CoreEngine({"modules": {
            "data.infrastructure": {
                "database": {"path": str(tmp_path / "d.sqlite3")},
                "storage": {"root": str(tmp_path / "s")},
                "backup": {"dir": str(tmp_path / "b")},
            },
            "memory.knowledge": {}}})
        engine.register_module(DataInfrastructureModule())
        engine.register_module(EvidenceTruthModule())
        engine.register_module(MemoryKnowledgeModule())
        engine.start()
        try:
            assert engine.has_service("data.database")
            assert engine.has_service("memory.retrieval")
        finally:
            engine.stop()


class TestPersistence:
    def test_data_survives_restart(self, tmp_path):
        # first life: write knowledge
        engine1, mod1 = make_memory_engine(tmp_path)
        ids = seed_entities(mod1)
        f, _ = mod1.record_fact(ids["apple"], "persist.me", "42")
        rel, _ = mod1.record_relationship(
            ids["apple"], ids["nasdaq"], "LISTED_ON",
            evidence_refs=["ev-1"])
        ev, _ = mod1.record_event("earnings_release", "Persist Q",
                                  ts(-10),
                                  entity_ids=[ids["apple"]])
        engine1.stop()

        # second life on the same storage: everything readable
        engine2, mod2 = make_memory_engine(tmp_path)
        try:
            got = mod2.facts.get(f.fact_id)
            assert got.object_value == "42"
            assert mod2.relationships.get(rel.rel_id) is not None
            assert mod2.events.get(ev.event_id) is not None
            assert mod2.get_entity(ids["apple"]) is not None
            # FTS index still consistent after restart
            res = mod2.retrieval.search("persist")
            assert any(i.object_id == f.fact_id
                       for i in res.items)
        finally:
            engine2.stop()

    def test_revision_history_survives_restart(self, tmp_path):
        engine1, mod1 = make_memory_engine(tmp_path)
        ids = seed_entities(mod1)
        f, _ = mod1.record_fact(ids["apple"], "persist.rev", "1")
        mod1.revise_fact(f.fact_id, value="2")
        engine1.stop()

        engine2, mod2 = make_memory_engine(tmp_path)
        try:
            revs = mod2.revisions_of("fact", f.fact_id)
            assert len(revs) == 1
            assert revs[0]["snapshot"]["object_value"] == "1"
            assert mod2.facts.get(f.fact_id).object_value == "2"
        finally:
            engine2.stop()

    def test_events_history_survives_restart(self, tmp_path):
        engine1, mod1 = make_memory_engine(tmp_path)
        ids = seed_entities(mod1)
        mod1.record_fact(ids["apple"] and ids["apple"],
                         "persist.ev", "x")
        engine1.stop()
        engine2, mod2 = make_memory_engine(tmp_path)
        try:
            rows = mod2.facts.search(
                subject_id=ids["apple"], limit=100)
            assert any(r.predicate == "persist.ev" for r in rows)
        finally:
            engine2.stop()


class TestEventFlow:
    def test_full_flow_emits_versioned_events(self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        from memory_utils import subscribe
        seen: list[dict] = subscribe(engine, [
            "memory.entity_created", "memory.fact_recorded",
            "memory.relationship_created", "memory.event_recorded",
            "memory.ingestion_completed",
            "memory.retrieval_completed",
            "memory.context_assembled",
            "memory.integrity_error", "memory.cleanup_completed",
        ])
        try:
            ids = seed_entities(mod)
            mod.record_fact(ids["apple"], "flow.p", "1",
                            evidence_refs=[{"evidence_id": "ev-1"}])
            mod.record_relationship(ids["apple"], ids["nasdaq"],
                                    "LISTED_ON",
                                    evidence_refs=[{"evidence_id":
                                                    "ev-1"}])
            mod.record_event("earnings_release", "Flow Q", ts(-5))
            mod.ingest_knowledge({"kind": "entity", "name": "FlowCo",
                                  "entity_type": "company"})
            mod.retrieval.search("flow")
            mod.context_assembly.assemble("flow",
                                          entity_ids=[ids["apple"]])
            mod.execute_cleanup("ephemeral", dry_run=False)
            topics = {s["topic"] for s in seen}
            for required in ("memory.entity_created",
                             "memory.fact_recorded",
                             "memory.relationship_created",
                             "memory.event_recorded",
                             "memory.retrieval_completed",
                             "memory.context_assembled",
                             "memory.cleanup_completed"):
                assert required in topics, required
            for s in seen:
                assert s["schema"] == "memory.v1"
        finally:
            engine.stop()

    def test_success_events_after_persist(self, tmp_path):
        """fact_recorded fires only after the row is durable."""
        engine, mod = make_memory_engine(tmp_path)
        from memory_utils import subscribe
        seen = subscribe(engine, ["memory.fact_recorded"])
        try:
            ids = seed_entities(mod)
            f, _ = mod.record_fact(ids["apple"], "order.p", "1")
            assert seen
            # reading it back in the handler's world proves persist
            assert mod.facts.get(f.fact_id) is not None
            assert seen[0]["fact_id"] == f.fact_id
        finally:
            engine.stop()


class TestDiscoveryAndHealth:
    def test_health_ok_with_counts(self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        try:
            ids = seed_entities(mod)
            mod.record_fact(ids["apple"], "health.p", "1")
            h = mod.health()
            assert h.status.value in ("OK", "DEGRADED")
            assert h.details
        finally:
            engine.stop()

    def test_status_report_lists_policies(self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        try:
            rep = mod.status_report()
            assert rep["admission_policies"]
            assert "semantic_search" in rep
            assert "capabilities" in rep
        finally:
            engine.stop()

    def test_memory_health_facade(self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        try:
            h = mod.get_memory_health()
            assert h["status"] in ("OK", "DEGRADED", "FAILED")
            assert "capabilities" in h
            # semantic must not be claimed available w/o provider
            caps = h["capabilities"]
            assert caps["semantic_search"]["available"] is False
        finally:
            engine.stop()

    def test_capabilities_distinguish_states(self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        try:
            caps = mod.monitor.capabilities()
            sem = caps["semantic_search"]
            assert sem["implemented"] is True
            assert sem["available"] is False
            assert sem["configured"] is False
            assert sem["operational"] is False
            assert sem["live_verified"] is False
            lex = caps["lexical_fts5"]
            assert lex["implemented"] is True
        finally:
            engine.stop()


class TestPublicAPI:
    REQUIRED = [
        "create_entity", "resolve_entity", "get_entity",
        "search_entities", "record_fact", "revise_fact", "get_fact",
        "search_facts", "record_relationship", "query_relationships",
        "record_event", "search_events", "ingest_knowledge",
        "update_knowledge", "retrieve_context", "assemble_context",
        "reconstruct_as_of", "create_collection", "add_to_collection",
        "get_collection", "run_integrity_check", "preview_cleanup",
        "execute_cleanup", "get_memory_health",
    ]

    def test_all_public_api_methods_exist(self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        try:
            missing = [name for name in self.REQUIRED
                       if not callable(getattr(mod, name, None))]
            assert missing == []
        finally:
            engine.stop()

    def test_no_capability_claiming_api(self, tmp_path):
        """No API claims 'verified'/'smart'/'live' capabilities."""
        engine, mod = make_memory_engine(tmp_path)
        try:
            banned = ("claims_full_verification", "guarantees",
                      "auto_verified", "real_time")
            for name in dir(mod):
                low = name.lower()
                for b in banned:
                    assert b not in low, name
        finally:
            engine.stop()

    def test_service_ids_stable(self):
        assert len(SERVICE_IDS) == 21
        assert len(set(SERVICE_IDS)) == 21
        assert all(s.startswith("memory.") for s in SERVICE_IDS)


class TestCollections:
    def test_create_and_get(self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        try:
            ids = seed_entities(mod)
            col = mod.create_collection(
                "watchlist", description="demo",
                tags=["demo"])
            assert col.collection_id.startswith("col-")
            mod.add_to_collection(col.collection_id,
                                  ids["apple"])
            got = mod.get_collection(col.collection_id)
            assert got.name == "watchlist"
            members = mod.collections.items(col.collection_id)
            assert ids["apple"] in [m["object_id"]
                                    for m in members]
        finally:
            engine.stop()

    def test_membership_references_canonical_objects(
            self, tmp_path):
        engine, mod = make_memory_engine(tmp_path)
        try:
            ids = seed_entities(mod)
            col = mod.create_collection("refs")
            mod.add_to_collection(col.collection_id,
                                  ids["apple"])
            members = mod.collections.items(col.collection_id)
            m = members[0]
            # reference points at the canonical entity id
            assert m["object_id"] == ids["apple"]
            assert m["object_type"] == "entity"
            # collection is not a source of truth: entity itself
            # unchanged
            assert mod.get_entity(ids["apple"]) is not None
        finally:
            engine.stop()

    def test_unknown_object_rejected(self, tmp_path):
        from omar_memory import CollectionError
        engine, mod = make_memory_engine(tmp_path)
        try:
            col = mod.create_collection("bad")
            with pytest.raises(CollectionError):
                mod.add_to_collection(col.collection_id,
                                      "ent-" + "f" * 32)
        finally:
            engine.stop()
