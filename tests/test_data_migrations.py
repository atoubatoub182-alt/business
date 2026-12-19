"""Groups 7+8: Migration engine & migration recovery."""

from __future__ import annotations

import pytest

from data_utils import make_engine, memory_engine
from omar_data import (
    Migration,
    MigrationError,
    MigrationRegistry,
    MigrationRunner,
    SchemaRegistry,
    TableSchema,
    ColumnDef,
)


def _v1(eng) -> None:
    eng.execute(
        "CREATE TABLE accounts (id TEXT PRIMARY KEY, "
        "namespace TEXT NOT NULL, name TEXT NOT NULL)"
    )


def _v2(eng) -> None:
    eng.execute("ALTER TABLE accounts ADD COLUMN balance TEXT")


def _v3(eng) -> None:
    eng.execute(
        "CREATE TABLE ledger (id TEXT PRIMARY KEY, "
        "account_id TEXT REFERENCES accounts(id))"
    )


def _failing(eng) -> None:
    eng.execute("CREATE TABLE partial (id TEXT PRIMARY KEY)")
    eng.execute("INSERT INTO partial (id) VALUES ('half')")
    raise RuntimeError("simulated crash mid-migration")


def _registry() -> MigrationRegistry:
    reg = MigrationRegistry()
    reg.add(Migration(1, "create_accounts", _v1, description="base"))
    reg.add(
        Migration(
            2, "add_balance", _v2, depends_on=(1,),
            description="add balance column",
        )
    )
    reg.add(Migration(3, "create_ledger", _v3, depends_on=(1, 2)))
    return reg


class TestMigrationRegistry:
    def test_ordered_by_version(self):
        reg = _registry()
        assert [m.version for m in reg.ordered()] == [1, 2, 3]

    def test_duplicate_version_rejected(self):
        reg = _registry()
        with pytest.raises(MigrationError) as exc:
            reg.add(Migration(2, "another", _v1))
        assert exc.value.code == "MIGRATION_CONFLICT"

    def test_unknown_dependency_rejected(self):
        # forward dependency (dep >= version) fails at construction
        with pytest.raises(MigrationError):
            Migration(2, "b", _v1, depends_on=(99,))
        # a LOWER-but-unregistered dependency fails at registry validate
        reg = MigrationRegistry()
        reg.add(Migration(2, "b", _v1, depends_on=(1,)))
        with pytest.raises(MigrationError) as exc:
            reg.validate()
        assert exc.value.code == "MIGRATION_MISSING_DEP"

    def test_forward_dependency_rejected(self):
        reg = MigrationRegistry()
        with pytest.raises(MigrationError):
            reg.add(Migration(1, "a", _v1, depends_on=(5,)))

    def test_invalid_version_or_id_rejected(self):
        with pytest.raises(MigrationError):
            Migration(0, "x", _v1)
        with pytest.raises(MigrationError):
            Migration(1, "", _v1)
        with pytest.raises(MigrationError):
            Migration(1, "x", "not-callable")  # type: ignore[arg-type]

    def test_checksum_stable_and_identity_sensitive(self):
        a = Migration(1, "x", _v1, description="d")
        b = Migration(1, "x", _v1, description="d")
        c = Migration(1, "x", _v1, description="changed")
        assert a.checksum == b.checksum
        assert a.checksum != c.checksum


class TestFreshDatabaseMigration:
    def test_migrate_from_scratch(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        assert runner.is_up_to_date() is False
        applied = runner.migrate()
        assert [a.version for a in applied] == [1, 2, 3]
        assert runner.is_up_to_date() is True
        assert eng.table_exists("accounts")
        assert eng.table_exists("ledger")
        cols = {r["name"] for r in eng.query("PRAGMA table_info(accounts)")}
        assert "balance" in cols
        eng.close()

    def test_history_recorded_with_checksums(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        runner.migrate()
        history = runner.applied()
        assert [h.version for h in history] == [1, 2, 3]
        for h in history:
            assert h.checksum
            assert h.applied_at
            assert h.duration_ms >= 0
        eng.close()

    def test_rerun_is_noop(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        runner.migrate()
        again = runner.migrate()
        assert again == []
        assert len(runner.applied()) == 3
        eng.close()

    def test_target_limits_versions(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        applied = runner.migrate(target=1)
        assert [a.version for a in applied] == [1]
        assert [m.version for m in runner.pending()] == [2, 3]
        runner.migrate()  # finish
        assert runner.is_up_to_date()
        eng.close()

    def test_status_report(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        st = runner.status()
        assert st["up_to_date"] is False
        assert len(st["pending"]) == 3
        runner.migrate()
        st = runner.status()
        assert st["up_to_date"] is True
        assert len(st["applied"]) == 3
        eng.close()

    def test_migration_emits_event(self, tmp_path):
        events: list[tuple[str, dict]] = []
        eng = make_engine(tmp_path)
        runner = MigrationRunner(
            eng, _registry(),
            emit=lambda topic, payload: events.append(
                (topic, dict(payload))
            ),
        )
        runner.migrate()
        topics = [t for t, _ in events]
        assert topics.count("data.migration.applied") == 3
        eng.close()

    def test_empty_registry_is_valid(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, MigrationRegistry())
        assert runner.migrate() == []
        assert runner.is_up_to_date()
        eng.close()


class TestUpgradeOldDatabase:
    def test_partial_migration_then_complete(self, tmp_path):
        """Old DB has v1 only; upgrading applies 2 and 3."""
        eng = make_engine(tmp_path)
        full = _registry()
        reg1 = MigrationRegistry()
        reg1.add(full.get(1))  # byte-identical v1 (same checksum)
        runner1 = MigrationRunner(eng, reg1)
        runner1.migrate()
        # seed old data
        eng.execute(
            "INSERT INTO accounts VALUES ('a1', 'finance', 'Cash')"
        )

        # upgrade with the full registry
        runner2 = MigrationRunner(eng, full)
        pending = [m.version for m in runner2.pending()]
        assert pending == [2, 3]
        runner2.migrate()
        # data preserved through upgrade
        rows = eng.query("SELECT * FROM accounts")
        assert rows == [
            {"id": "a1", "namespace": "finance", "name": "Cash",
             "balance": None}
        ]
        eng.close()

    def test_data_preserved_across_all_migrations(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        runner.migrate()
        eng.execute(
            "INSERT INTO accounts (id, namespace, name) "
            "VALUES ('a1', 'finance', 'Cash')"
        )
        eng.execute(
            "INSERT INTO ledger VALUES ('l1', 'a1')"
        )
        # run migrate again (no-op) — nothing lost
        runner.migrate()
        assert eng.query("SELECT COUNT(*) c FROM accounts")[0]["c"] == 1
        assert eng.query("SELECT COUNT(*) c FROM ledger")[0]["c"] == 1
        eng.close()


class TestMigrationRecovery:
    def test_crash_mid_migration_rolls_back_completely(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = MigrationRegistry()
        reg.add(Migration(1, "create_accounts", _v1))
        reg.add(Migration(2, "boom", _failing, depends_on=(1,)))
        runner = MigrationRunner(eng, reg)
        runner.migrate(target=1)

        with pytest.raises(MigrationError) as exc:
            runner.migrate()
        assert exc.value.code == "MIGRATION_FAILED"

        # history must NOT contain the failed migration
        assert [h.version for h in runner.applied()] == [1]
        # its partial DDL must be rolled back too (atomic)
        assert eng.table_exists("partial") is False
        # pending again — retry is safe
        assert [m.version for m in runner.pending()] == [2]
        eng.close()

    def test_fixed_migration_applies_on_retry(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = MigrationRegistry()
        reg.add(Migration(1, "create_accounts", _v1))
        reg.add(Migration(2, "flaky", _failing, depends_on=(1,)))
        runner = MigrationRunner(eng, reg)
        runner.migrate(target=1)
        with pytest.raises(MigrationError):
            runner.migrate()

        # author ships a fixed version-2
        reg2 = MigrationRegistry()
        reg2.add(Migration(1, "create_accounts", _v1))
        reg2.add(Migration(2, "flaky_fixed", _v2_fixed, depends_on=(1,)))
        runner2 = MigrationRunner(eng, reg2)
        applied = runner2.migrate()
        assert [a.version for a in applied] == [2]
        assert eng.table_exists("accounts")
        cols = {r["name"] for r in eng.query("PRAGMA table_info(accounts)")}
        assert "balance" in cols
        eng.close()

    def test_missing_migration_detected(self, tmp_path):
        """DB has a version the registry does not know -> refuse."""
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        runner.migrate()
        # simulate an unknown applied migration
        eng.execute(
            "INSERT INTO _data_migrations VALUES "
            "(99, 'ghost', 'x', '2026-01-01T00:00:00+00:00', 0.0)"
        )
        with pytest.raises(MigrationError) as exc:
            runner.validate_history()
        assert exc.value.code == "MIGRATION_MISSING"
        eng.close()

    def test_checksum_mismatch_detected(self, tmp_path):
        """Migration edited after apply -> refuse to proceed."""
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        runner.migrate()
        # tamper with stored checksum
        eng.execute(
            "UPDATE _data_migrations SET checksum = 'tampered' "
            "WHERE version = 2"
        )
        with pytest.raises(MigrationError) as exc:
            runner.validate_history()
        assert exc.value.code == "MIGRATION_CHECKSUM_MISMATCH"
        eng.close()

    def test_migration_id_change_detected(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        runner.migrate()
        reg2 = MigrationRegistry()
        reg2.add(Migration(1, "create_accounts_RENAMED", _v1))
        reg2.add(Migration(2, "add_balance", _v2, depends_on=(1,)))
        reg2.add(Migration(3, "create_ledger", _v3, depends_on=(1, 2)))
        runner2 = MigrationRunner(eng, reg2)
        with pytest.raises(MigrationError) as exc:
            runner2.validate_history()
        assert exc.value.code == "MIGRATION_CONFLICT"
        eng.close()

    def test_conflicting_registries_rejected_at_add(self):
        reg = _registry()
        with pytest.raises(MigrationError):
            reg.add(Migration(1, "different", _v1))

    def test_rollback_with_down(self, tmp_path):
        eng = make_engine(tmp_path)

        def down_ledger(eng) -> None:
            eng.execute("DROP TABLE IF EXISTS ledger")

        reg = MigrationRegistry()
        reg.add(Migration(1, "create_accounts", _v1))
        reg.add(
            Migration(3, "create_ledger", _v3, depends_on=(1,),
                     down=down_ledger)
        )
        runner = MigrationRunner(eng, reg)
        runner.migrate()
        assert eng.table_exists("ledger")

        rolled = runner.rollback(to_version=1)
        assert rolled == [3]
        assert eng.table_exists("ledger") is False
        assert [h.version for h in runner.applied()] == [1]
        # can migrate forward again
        runner.migrate()
        assert eng.table_exists("ledger")
        eng.close()

    def test_rollback_without_down_refused(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        runner.migrate()
        with pytest.raises(MigrationError) as exc:
            runner.rollback(to_version=1)
        assert exc.value.code == "MIGRATION_NO_ROLLBACK"
        eng.close()

    def test_rollback_nothing_to_do(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        runner.migrate()
        assert runner.rollback(to_version=3) == []
        eng.close()

    def test_reopen_engine_keeps_history_and_schema(self, tmp_path):
        eng = make_engine(tmp_path)
        runner = MigrationRunner(eng, _registry())
        runner.migrate()
        eng.close()
        eng2 = make_engine(tmp_path)
        runner2 = MigrationRunner(eng2, _registry())
        assert runner2.is_up_to_date()
        assert eng2.table_exists("accounts")
        eng2.close()


def _v2_fixed(eng) -> None:
    eng.execute("ALTER TABLE accounts ADD COLUMN balance TEXT")
