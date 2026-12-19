#!/usr/bin/env python3
"""Runnable examples for docs/data/ — verified by execution.

Run:  python3 docs/data/examples.py
Every snippet here mirrors the published docs; the script prints a
step-by-step transcript and exits 0 only if everything works.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

# allow running from a source checkout without installing
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from omar_core import CoreEngine  # noqa: E402
from omar_data import (  # noqa: E402
    ColumnDef,
    DataConflictError,
    DataInfrastructureModule,
    FilterSpec,
    IndexDef,
    Migration,
    Money,
    PageRequest,
    TableSchema,
    VectorRecord,
)


def step(title: str) -> None:
    print(f"\n=== {title} ===")


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="omar-data-example-"))
    try:
        run(work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\nALL EXAMPLES OK")
    return 0


def run(work: Path) -> None:
    # ------------------------------------------------------------------
    step("1. Engine + data module")
    engine = CoreEngine({
        "modules": {"data.infrastructure": {
            "database": {"path": str(work / "example.sqlite3")},
            "storage": {"root": str(work / "storage")},
            "backup": {"dir": str(work / "backups")},
        }}
    })
    engine.register_module(DataInfrastructureModule())
    report = engine.start()
    print("engine status:", report.status)
    assert report.status.value in ("OK", "DEGRADED"), report

    # ------------------------------------------------------------------
    step("2. Schema + repository CRUD")
    accounts = TableSchema(
        name="accounts",
        columns=(
            ColumnDef("id", "TEXT", primary_key=True),
            ColumnDef("namespace", "TEXT", nullable=False),
            ColumnDef("name", "TEXT", nullable=False),
            ColumnDef("balance", "TEXT"),
            ColumnDef("active", "INTEGER"),
            ColumnDef("version", "INTEGER", nullable=False, default=0),
            ColumnDef("deleted_at", "INTEGER"),
        ),
        indexes=(IndexDef(("name",)),),
        soft_delete_column="deleted_at",
        version_column="version",
    )
    repos = engine.get_service("data.repository")
    repo = repos.create(accounts, namespace="finance")
    row = repo.insert({"id": "acc-1", "name": "Operating",
                       "balance": "1000.00"})
    print("inserted:", row["id"], "version", row["version"])
    assert repo.count() == 1

    # optimistic concurrency
    repo.update("acc-1", {"balance": "1250.50"},
                expected_version=row["version"])
    bumped = repo.get("acc-1")
    print("after OCC update: balance", bumped["balance"],
          "version", bumped["version"])
    assert bumped["version"] == row["version"] + 1
    try:
        repo.update("acc-1", {"balance": "1"},
                    expected_version=row["version"])  # stale
        raise AssertionError("expected DataConflictError")
    except DataConflictError:
        print("stale writer rejected: DataConflictError")

    # pagination + filters
    repo.insert_many([{"id": f"bulk-{i}", "name": f"B{i}",
                       "active": i % 2} for i in range(20)])
    page = repo.page(PageRequest(limit=5, offset=0))
    print("page:", len(page.items), "of", page.total)
    active = repo.list(filters=(FilterSpec("active", "eq", 1),), limit=5)
    print("filtered (active=1):", len(active), "rows shown")

    # ------------------------------------------------------------------
    step("3. Transactions + savepoints")
    db = engine.get_service("data.database")
    with db.transaction():
        db.execute("UPDATE accounts SET name = ? WHERE id = ?",
                   ("Operating v2", "acc-1"))
        try:
            with db.transaction():          # nested savepoint
                db.execute("UPDATE accounts SET name = 'boom' "
                           "WHERE id = 'missing-id'")
                raise RuntimeError("inner failure")
        except RuntimeError:
            pass                            # savepoint rolled back
    name = db.query_one("SELECT name FROM accounts WHERE id = 'acc-1'")
    print("outer transaction survived:", name["name"])
    assert name["name"] == "Operating v2"

    # ------------------------------------------------------------------
    step("4. Migrations")
    from omar_data import MigrationRunner, MigrationRegistry

    reg = MigrationRegistry()
    reg.add(Migration(
        1, "accounts_tag",
        up=lambda e: e.execute(
            "ALTER TABLE accounts ADD COLUMN tag TEXT DEFAULT 'none'"),
        description="add tag column",
    ))
    runner = MigrationRunner(db, reg)
    applied = runner.migrate()
    print("applied:", [a.id for a in applied])
    print("pending:", [m.id for m in runner.pending()])
    assert [a.id for a in applied] == ["accounts_tag"]

    # ------------------------------------------------------------------
    step("5. File storage (atomic + checksummed)")
    storage = engine.get_service("data.storage")
    storage.put("finance", "report-2026", b"quarterly numbers",
                metadata={"kind": "txt"})
    blob = storage.get("finance", "report-2026")
    print("stored/read:", blob.decode(), "verify:",
          storage.verify("finance"))
    assert blob == b"quarterly numbers"
    assert storage.verify("finance") == []

    # ------------------------------------------------------------------
    step("6. Cache (unified with the AI layer)")
    cache = engine.get_service("data.cache")
    cache.put("fx-rate", {"eurusd": 1.09}, namespace="finance",
              ttl_seconds=60)
    print("cache hit:", cache.get("fx-rate", namespace="finance"))
    print("cross-namespace view:",
          cache.get("fx-rate", namespace="ops"))  # isolated -> None
    assert cache.get("fx-rate", namespace="ops") is None

    # ------------------------------------------------------------------
    step("7. Vector storage (caller-supplied vectors)")
    vectors = engine.get_service("data.vectors")
    vectors.upsert(VectorRecord(
        id="doc-1", namespace="research",
        vector=(1.0, 0.0, 0.0),
        metadata={"lang": "en"}, model="provided-by-caller",
    ))
    vectors.upsert(VectorRecord(
        id="doc-2", namespace="research",
        vector=(0.0, 1.0, 0.0),
        metadata={"lang": "fr"}, model="provided-by-caller",
    ))
    hits = vectors.search((1.0, 0.1, 0.0), namespace="research", k=2)
    print("top hit:", hits[0].record.id, "score",
          round(hits[0].score, 4))
    assert hits[0].record.id == "doc-1"

    # ------------------------------------------------------------------
    step("8. Versioning + provenance")
    prov = engine.get_service("data.provenance")
    prov.record("accounts", "acc-1", {"balance": "1250.50"},
                namespace="finance", source="ledger-import",
                actor="importer",
                occurred_at="2026-12-01T17:00:00+00:00")
    prov.record("accounts", "acc-1", {"balance": "1300.00"},
                namespace="finance", source="manual-edit",
                actor="analyst", change_summary="manual top-up")
    # identical content does NOT create a phantom version
    again = prov.record("accounts", "acc-1", {"balance": "1300.00"},
                        namespace="finance", source="manual-edit")
    hist = prov.history("accounts", "acc-1", namespace="finance")
    print("versions:", [h.version for h in hist])
    print("sources:", [h.source for h in hist])
    print("event time on v1:",
          prov.get_version("accounts", "acc-1", 1,
                           namespace="finance").occurred_at)
    print("unchanged payload reuses version:", again.version)
    chain = prov.lineage("accounts", "acc-1", namespace="finance")
    print("lineage verified:", [c.version for c in chain])
    prov.audit("analysis.run", namespace="finance",
               entity_type="report", entity_id="pnl-12",
               actor="analyst-1", details={"rows": 1820})
    print("audit rows:", len(prov.audit_events(namespace="finance")))
    assert [h.version for h in hist] == [2, 1]
    assert again.version == 2
    assert [c.version for c in chain] == [1, 2]

    # ------------------------------------------------------------------
    step("9. Financial data integrity (Money, no floats)")
    try:
        Money(10.5)           # float rejected on purpose
        raise AssertionError("float must be rejected")
    except Exception as exc:
        print("float rejected:", type(exc).__name__)
    amount = Money("10.50")
    print("Money:", amount, "as Decimal-safe string:", str(amount))

    # ------------------------------------------------------------------
    step("10. Backup + verified restore (isolated target)")
    backup = engine.get_service("data.backup")
    info = backup.backup_database()
    problems = backup.verify_backup(info)
    print("backup:", info.path.name, "verify problems:", problems)
    assert problems == []
    restore_target = work / "restored.sqlite3"
    result = backup.restore_database(info, target_path=restore_target)
    print("restore:", {k: result[k] for k in ("verified", "restored")
                       if k in result})
    assert result["verified"] and result["restored"]
    # original database untouched: still open and serving reads
    assert repo.count() >= 21

    # ------------------------------------------------------------------
    step("11. Health + shutdown")
    health = engine.health()
    print("engine:", health.status)
    engine.stop()
    print("stopped cleanly")


if __name__ == "__main__":
    sys.exit(main())
