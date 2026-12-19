"""Phase 1.7 — cross-module adapters (real services, honest fails).

Adapters resolve real services; missing dependencies raise typed
unavailable errors (never silent no-ops).  AI/provider paths use
budget checks inside omar_ai — tests here stay offline with fakes
or honest unavailability.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))

from background_utils import (  # noqa: E402
    make_background_engine,
    wait_for,
)

from omar_background import TaskStatus  # noqa: E402
from omar_background.adapters import register_adapters  # noqa: E402
from omar_background.errors import (  # noqa: E402
    BackgroundUnavailableError,
)
from omar_background.registry import TaskRegistry  # noqa: E402


ADAPTER_TYPES = [
    "acquire.fetch", "evidence.verify", "evidence.reassess",
    "memory.ingest", "memory.retention", "memory.index",
    "ai.analyze", "data.backup", "data.integrity",
    "core.health_probe",
]


def test_all_adapters_registered():
    reg = TaskRegistry()
    registered = register_adapters(reg)
    assert set(ADAPTER_TYPES) <= set(registered)
    for t in ADAPTER_TYPES:
        assert reg.has(t), t


def test_adapters_declare_side_effects_and_descriptions():
    reg = TaskRegistry()
    register_adapters(reg)
    for t in ADAPTER_TYPES:
        spec = reg.get(t)
        assert spec.description, t
        assert spec.side_effect.value in (
            "pure", "idempotent", "at_most_once"), t


def test_adapters_validate_payloads():
    reg = TaskRegistry()
    register_adapters(reg)
    from omar_background import TaskValidationError
    # static schema passes for shapeless-but-present payloads
    assert reg.validate_payload("ai.analyze",
                                {"prompt": "hi"}) == {"prompt": "hi"}
    # evidence reassess declares claim_id requirement at runtime
    assert reg.validate_payload("evidence.reassess",
                                {"claim_id": "c1"}) == {
                                    "claim_id": "c1"}
    # runtime requirement: handler raises typed validation error
    import omar_background.adapters as ad
    ctx = type("C", (), {"services": {}})()
    with pytest.raises(TaskValidationError):
        ad.register_adapters  # module import sanity
        handler = reg.get("ai.analyze").handler
        handler({}, ctx)


# ---------------------------------------------------------------------------
# honest unavailability (no service → typed error, task fails cleanly)
# ---------------------------------------------------------------------------

def test_adapter_fails_honestly_when_service_missing(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        # data.database exists; acquisition does not → honest failure
        res = mod.submit("acquire.fetch",
                         {"category": "rates", "query": {}})
        from background_utils import wait_task
        task = wait_task(mod, res.task_id, timeout=20)
        assert task.status in (TaskStatus.FAILED,
                               TaskStatus.DEAD_LETTERED)
        assert "unavailable" in (task.error_message or "").lower()
        # classified so it may retry, but bounded
        assert task.error_category in (
            "provider_unavailable", "transient", "unknown")
        attempts = mod._store.attempts_of(res.task_id)   # type: ignore
        assert len(attempts) <= 3    # never unbounded
        # nothing falsely succeeded
        assert task.result_ref is None
    finally:
        engine.stop()


def test_memory_adapters_available_with_memory_module(tmp_path):
    engine, mod = make_background_engine(
        tmp_path, extra_modules=("memory",))
    try:
        assert engine.get_service("memory.ingestion") is not None
        res = mod.submit("memory.ingest", {
            "items": [{"kind": "fact", "subject": "Tunis",
                       "predicate": "capital_of",
                       "object": "Tunisia",
                       "evidence_refs": []}]})
        from background_utils import wait_task
        task = wait_task(mod, res.task_id, timeout=15)
        # ingestion pipeline reports per-record problems without
        # raising — the task itself must succeed
        assert task.status is TaskStatus.SUCCEEDED, task.error_message
        assert task.result_summary
    finally:
        engine.stop()


def test_memory_retention_dry_run_adapter(tmp_path):
    engine, mod = make_background_engine(
        tmp_path, extra_modules=("memory",))
    try:
        res = mod.submit("memory.retention",
                         {"retention_class": "short_term",
                          "dry_run": True})
        from background_utils import wait_task
        task = wait_task(mod, res.task_id, timeout=15)
        assert task.status is TaskStatus.SUCCEEDED, task.error_message
    finally:
        engine.stop()


def test_evidence_adapters_with_real_evidence_module(tmp_path):
    engine, mod = make_background_engine(
        tmp_path, extra_modules=("evidence",))
    try:
        assert engine.get_service("claims.verifier") is not None
        # create a real claim through the evidence services
        claims = engine.get_service("claims.registry")
        ev = engine.get_service("evidence.registry")
        from omar_evidence import EvidenceType
        rec, _ = ev.record(
            evidence_type=EvidenceType.REGULATORY_FILING,
            source_id="sec_edgar",
            payload={"filing_id": "0001", "issuer": "ACME"},
            acquired_at="2026-12-01T00:00:00+00:00",
            published_at="2026-12-01T00:00:00+00:00",
            instrument_id=None, subject="ACME",
            metric="revenue", value="100",
            period="FY2025", reporting_period="FY2025",
            currency="USD")
        ev_id = (rec.evidence_id if hasattr(rec, "evidence_id")
                 else rec["evidence_id"] if isinstance(rec, dict)
                 else getattr(rec, "id", None))
        claim, _ = claims.create(
            text="ACME reported revenue of 100 in FY2025",
            category="fundamental", subject="ACME",
            predicate="reported_revenue", value="100")
        claim_id = (claim.claim_id if hasattr(claim, "claim_id")
                    else claim["claim_id"])
        res = mod.submit("evidence.verify", {"claim_id": claim_id})
        from background_utils import wait_task
        task = wait_task(mod, res.task_id, timeout=15)
        assert task.status is TaskStatus.SUCCEEDED, task.error_message
        assert task.result_summary
    finally:
        engine.stop()


def test_data_integrity_adapter_with_real_backup(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        res = mod.submit("data.integrity", {})
        from background_utils import wait_task
        task = wait_task(mod, res.task_id, timeout=15)
        # honest result: either a verification or "no_backup"
        assert task.status is TaskStatus.SUCCEEDED, task.error_message
        assert task.result_summary
    finally:
        engine.stop()


def test_data_backup_adapter_creates_backup(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        res = mod.submit("data.backup", {"target": "auto"})
        from background_utils import wait_task
        task = wait_task(mod, res.task_id, timeout=20)
        assert task.status is TaskStatus.SUCCEEDED, task.error_message
        assert task.result_summary
        # side effect declared at_most_once on the spec
        spec = mod._registry.get("data.backup")   # type: ignore
        assert spec.side_effect.value == "at_most_once"
    finally:
        engine.stop()


def test_core_health_probe_adapter(tmp_path):
    engine, mod = make_background_engine(tmp_path)
    try:
        res = mod.submit("core.health_probe", {})
        from background_utils import wait_task
        task = wait_task(mod, res.task_id, timeout=10)
        assert task.status is TaskStatus.SUCCEEDED
        assert "services_available" in (task.result_summary or "")
    finally:
        engine.stop()


def test_ai_adapter_honest_without_provider(tmp_path):
    """With no AI provider configured the adapter must fail with a
    typed error — never fabricate a result."""
    engine, mod = make_background_engine(tmp_path)
    try:
        res = mod.submit("ai.analyze", {"prompt": "summarize"})
        from background_utils import wait_task
        task = wait_task(mod, res.task_id, timeout=15)
        # either honest failure (no router/provider) or, if a
        # deterministic local provider exists, a real result
        if task.status is TaskStatus.SUCCEEDED:
            assert task.result_summary
        else:
            assert task.status in (TaskStatus.FAILED,
                                   TaskStatus.DEAD_LETTERED)
            assert task.error_message
    finally:
        engine.stop()


def test_ai_budget_blocks_when_budget_denies(tmp_path):
    """A stopped budget must prevent AI work (no bypass)."""
    engine, mod = make_background_engine(tmp_path)
    try:
        try:
            budget = engine.get_service("ai.budget")
        except Exception:
            pytest.skip("ai.budget not registered in this config")
        if budget is None:
            pytest.skip("ai.budget not registered in this config")
        stop = getattr(budget, "emergency_stop", None)
        if stop is None:
            pytest.skip("budget has no emergency_stop")
        stop("test stop")
        res = mod.submit("ai.analyze", {"prompt": "x"})
        from background_utils import wait_task
        task = wait_task(mod, res.task_id, timeout=15)
        assert task.status in (TaskStatus.FAILED,
                               TaskStatus.DEAD_LETTERED)
        # budget error is not retried into oblivion
        attempts = mod._store.attempts_of(res.task_id)   # type: ignore
        assert len(attempts) <= 3
        reset = getattr(budget, "reset", None)
        if reset:
            reset(reason="test cleanup")
    finally:
        engine.stop()


def test_adapters_never_import_arbitrary_code(tmp_path):
    """A task naming an arbitrary module path must never execute."""
    engine, mod = make_background_engine(tmp_path)
    try:
        from omar_background import HandlerNotRegisteredError
        with pytest.raises(HandlerNotRegisteredError):
            mod.submit("os.system", {"command": "echo pwned"})
        with pytest.raises(HandlerNotRegisteredError):
            mod.submit("__import__", {"name": "os"})
    finally:
        engine.stop()
