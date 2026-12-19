"""Group 24: Data failure injection — real failure paths."""

from __future__ import annotations

import pytest

from data_utils import (
    accounts_schema,
    make_engine,
    memory_engine,
    registry_with,
)
from omar_data import (
    ColumnDef,
    DataConnectionError,
    DataError,
    DataIntegrityError,
    DataNotFoundError,
    FileStorageEngine,
    FilterSpec,
    Migration,
    MigrationError,
    MigrationRegistry,
    MigrationRunner,
    QuotaExceededError,
    Repository,
    SchemaRegistry,
    StorageError,
    TableSchema,
)


class TestDatabaseFailureInjection:
    def test_execute_on_closed_engine_raises(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        eng.close()
        with pytest.raises(DataConnectionError):
            eng.execute("SELECT 1")

    def test_query_on_closed_engine_raises(self, tmp_path):
        eng = make_engine(tmp_path)
        eng.close()
        with pytest.raises(DataConnectionError):
            eng.query("SELECT 1")

    def test_transaction_commit_after_close(self, tmp_path):
        eng = make_engine(tmp_path)
        tx = eng.begin()
        eng.close()
        with pytest.raises(DataConnectionError):
            tx.commit()

    def test_constraint_violation_surfaces_typed(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        eng.execute('INSERT INTO t (id, n) VALUES ("x", 1)')
        with pytest.raises(DataIntegrityError) as ei:
            eng.execute('INSERT INTO t (id, n) VALUES ("x", 2)')
        assert ei.value.code == "UNIQUE_VIOLATION"
        assert "t" in str(ei.value)
        eng.close()

    def test_foreign_key_violation_typed(self, tmp_path):
        eng = make_engine(tmp_path)
        eng.execute("CREATE TABLE parent (id TEXT PRIMARY KEY)")
        eng.execute(
            'CREATE TABLE child (id TEXT PRIMARY KEY, pid TEXT, '
            'FOREIGN KEY (pid) REFERENCES parent(id))'
        )
        with pytest.raises(DataIntegrityError) as ei:
            eng.execute(
                'INSERT INTO child (id, pid) VALUES ("c", "missing")'
            )
        assert ei.value.code == "FOREIGN_KEY_VIOLATION"
        # nothing partial landed
        assert eng.query("SELECT COUNT(*) c FROM child")[0]["c"] == 0
        eng.close()

    def test_syntax_error_is_data_error(self, tmp_path):
        eng = make_engine(tmp_path)
        with pytest.raises(DataError):
            eng.execute("SELEC 1")
        eng.close()

    def test_savepoint_rollback_preserves_outer(self, tmp_path):
        """If an inner unit of work fails, the outer transaction and its
        data survive — no partial writes."""
        eng = make_engine(tmp_path)
        _mk(eng)
        with eng.transaction():
            eng.execute('INSERT INTO t (id, n) VALUES ("keep", 1)')
            try:
                with eng.transaction():
                    eng.execute('INSERT INTO t (id, n) VALUES ("bad", 2)')
                    raise RuntimeError("unit failed")
            except RuntimeError:
                pass
            assert eng.query("SELECT id FROM t") == [{"id": "keep"}]
        assert eng.query("SELECT id FROM t") == [{"id": "keep"}]
        eng.close()

    def test_mid_transaction_crash_loses_uncommitted_only(self, tmp_path):
        """Process-crash semantics: uncommitted work vanishes, committed
        work survives a reopen."""
        eng = make_engine(tmp_path, name="crash.sqlite3")
        _mk(eng)
        eng.execute('INSERT INTO t (id, n) VALUES ("committed", 1)')
        eng.begin()
        eng.execute('INSERT INTO t (id, n) VALUES ("uncommitted", 2)')
        # simulate a hard crash: kill the connection with the
        # transaction still open — no COMMIT ever runs
        eng._conn().close()
        eng.close()
        reopened = make_engine(tmp_path, name="crash.sqlite3")
        rows = reopened.query("SELECT id FROM t")
        assert rows == [{"id": "committed"}]
        reopened.close()
        assert (tmp_path / "crash.sqlite3").exists()


class TestRepositoryFailureInjection:
    def test_get_missing_returns_none(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        assert repo.get("nope") is None
        assert repo.exists("nope") is False
        eng.close()

    def test_get_or_raise_has_context(self, tmp_path):
        from omar_data import RowNotFound

        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        with pytest.raises(RowNotFound) as ei:
            repo.get_or_raise("nope")
        assert ei.value.context.get("table") == "accounts"
        assert "nope" in str(ei.value)
        eng.close()

    def test_create_duplicate_pk_surfaces_unique(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        repo.insert({"id": "a1", "name": "first"})
        with pytest.raises(DataIntegrityError) as ei:
            repo.insert({"id": "a1", "name": "second"})
        assert ei.value.code == "UNIQUE_VIOLATION"
        # the failed insert left no partial row
        assert repo.count() == 1
        assert repo.get("a1")["name"] == "first"
        eng.close()

    def test_failed_bulk_insert_is_atomic(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        repo.insert({"id": "keep", "name": "first"})
        with pytest.raises(DataIntegrityError):
            repo.insert_many([
                {"id": "b1", "name": "ok"},
                {"id": "keep", "name": "dup"},  # conflicts with existing
                {"id": "b3", "name": "ok"},
            ])
        # nothing from the failed batch landed
        assert repo.count() == 1
        assert repo.get("b1") is None
        assert repo.get("b3") is None
        eng.close()

    def test_update_missing_row_raises(self, tmp_path):
        from omar_data import RowNotFound

        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        with pytest.raises(RowNotFound):
            repo.update("ghost", {"name": "x"})
        eng.close()

    def test_filter_on_missing_value_returns_empty(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        repo.insert({"id": "a1", "name": "present"})
        rows = repo.list(filters=(FilterSpec("name", "eq", "ghost"),))
        assert rows == []
        assert repo.count(filters=(FilterSpec("name", "eq", "ghost"),)) == 0
        eng.close()

    def test_schema_drift_detected(self):
        """A column added outside the registry is reported as drift."""
        from omar_data import SchemaRegistry

        eng = memory_engine()
        reg = SchemaRegistry(eng)
        table = TableSchema(
            name="t_drift",
            columns=(
                ColumnDef("id", "TEXT", primary_key=True, nullable=False),
            ),
            namespace_column=None,
        )
        reg.register(table)
        reg.apply()
        # simulate an external/rogue change: add a column
        eng.execute("ALTER TABLE t_drift ADD extra TEXT")
        report = reg.detect_drift()
        assert report.has_drift
        assert report.extra_columns.get("t_drift") == ["extra"]
        assert report.missing_columns == {}
        # startup check tolerates additive drift (extra columns)
        reg.startup_check()
        # ...but detects a missing column as fatal
        eng.execute("ALTER TABLE t_drift RENAME TO t_moved")
        with pytest.raises(Exception) as ei:
            reg.startup_check()
        assert "SCHEMA_INCOMPATIBLE" in str(ei.value) or "missing" in str(
            ei.value
        )
        eng.close()


class TestStorageFailureInjection:
    def test_write_into_missing_root_parent_is_created(self, tmp_path):
        """A storage root that doesn't exist yet is created on demand —
        first write never fails for that reason."""
        s = FileStorageEngine(tmp_path / "deep" / "nested" / "root")
        s.put("finance", "a", b"x")
        assert s.get("finance", "a") == b"x"
        s.close()

    def test_corrupted_metadata_fails_verify_not_crash(self, tmp_path):
        s = FileStorageEngine(tmp_path / "store")
        s.put("finance", "k", b"v")
        meta = s._paths("finance", "k")[1]
        meta.write_bytes(b"not json at all")
        # verify reports the problem instead of raising
        problems = s.verify("finance")
        assert problems, "corruption must be reported"
        # index rebuild skips the corrupt sidecar (no crash)
        s._index = None
        rebuilt = s._ensure_index()
        assert ("finance", "k") not in rebuilt
        s.close()

    def test_corrupted_blob_fails_checksum_on_read(self, tmp_path):
        s = FileStorageEngine(tmp_path / "store")
        s.put("finance", "k", b"original bytes")
        blob, _ = s._paths("finance", "k")
        blob.write_bytes(b"tampered bytes!")
        with pytest.raises(StorageError) as ei:
            s.get("finance", "k")
        assert ei.value.code == "STORAGE_CORRUPT"
        # verify also flags it
        assert any(
            p["type"] == "checksum_mismatch" for p in s.verify("finance")
        )
        s.close()

    def test_quota_exceeded_leaves_store_consistent(self, tmp_path):
        s = FileStorageEngine(tmp_path / "q", quota_bytes=1000)
        s.put("finance", "a", b"x" * 400)
        with pytest.raises(QuotaExceededError):
            s.put("finance", "b", b"y" * 800)
        # first object intact, second absent, usage not corrupted
        assert s.get("finance", "a") == b"x" * 400
        with pytest.raises(DataNotFoundError):
            s.get("finance", "b")
        assert s.stats().total_bytes == 400
        assert s.stats().objects == 1
        s.close()

    def test_delete_missing_key_is_false(self, tmp_path):
        s = FileStorageEngine(tmp_path / "store")
        assert s.delete("finance", "ghost") is False
        s.close()

    def test_lost_index_rebuilds_from_metadata(self, tmp_path):
        """Sidecar metadata is the source of truth: wiping the in-memory
        index restores full visibility."""
        s = FileStorageEngine(tmp_path / "store")
        s.put("finance", "a", b"12345")
        s.put("finance", "b", b"67890")
        s._index = None  # simulate process restart / index loss
        rebuilt = s._ensure_index()
        assert len(rebuilt) == 2
        assert s.get("finance", "a") == b"12345"
        assert s.stats().objects == 2
        s.close()

    def test_meta_without_blob_is_quarantined_by_rebuild(self, tmp_path):
        s = FileStorageEngine(tmp_path / "store")
        s.put("finance", "a", b"12345")
        blob, _ = s._paths("finance", "a")
        blob.unlink()  # blob lost (disk fault)
        s._index = None
        rebuilt = s._ensure_index()
        # sidecar present so it still indexes, but verify flags it
        assert ("finance", "a") in rebuilt
        problems = s.verify("finance")
        assert any(p["type"] == "missing_blob" for p in problems)
        with pytest.raises(DataNotFoundError):
            s.get("finance", "a")
        s.close()


class TestMigrationFailureInjection:
    def test_apply_failure_rolls_back_and_stays_pending(self):
        def boom(eng):
            raise RuntimeError("disk on fire")

        reg = MigrationRegistry()
        reg.add(Migration(1, "ok", up=lambda e: None))
        reg.add(Migration(2, "bad", up=boom))
        runner = MigrationRunner(memory_engine(), reg)

        with pytest.raises(MigrationError) as ei:
            runner.migrate()
        assert ei.value.code == "MIGRATION_FAILED"
        assert "disk on fire" in str(ei.value)
        # v1 applied, v2 rolled back and still pending
        assert runner.applied_versions() == {1}
        assert [m.version for m in runner.pending()] == [2]
        # history consistent: no partial row for v2
        assert all(a.version != 2 for a in runner.applied())

    def test_failed_migration_can_be_retried(self):
        attempt = {"n": 0}

        def flaky(eng):
            attempt["n"] += 1
            if attempt["n"] == 1:
                raise RuntimeError("transient")

        reg = MigrationRegistry()
        reg.add(Migration(1, "flaky", up=flaky))
        runner = MigrationRunner(memory_engine(), reg)
        with pytest.raises(MigrationError):
            runner.migrate()
        assert [m.version for m in runner.pending()] == [1]
        runner.migrate()  # second attempt succeeds
        assert runner.applied_versions() == {1}
        assert attempt["n"] == 2

    def test_failed_migration_leaves_no_partial_schema(self):
        def half(eng):
            eng.execute("CREATE TABLE partial_a (id TEXT)")
            raise RuntimeError("dies after first statement")

        reg = MigrationRegistry()
        reg.add(Migration(1, "half", up=half))
        eng = memory_engine()
        runner = MigrationRunner(eng, reg)
        with pytest.raises(MigrationError):
            runner.migrate()
        # the whole step (DDL + history) rolled back atomically
        tables = eng.query(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
        names = {r["name"] for r in tables}
        assert "partial_a" not in names
        assert runner.applied_versions() == set()

    def test_validation_failure_blocks_apply(self):
        reg = MigrationRegistry()
        reg.add(Migration(1, "m", up=lambda e: None))
        eng = memory_engine()
        runner = MigrationRunner(eng, reg)
        runner.migrate()
        # tamper: swap the registered migration after apply
        reg._by_version[1] = Migration(1, "m", up=lambda e: None,
                                      description="TAMPERED")
        with pytest.raises(MigrationError) as ei:
            runner.migrate()
        assert ei.value.code == "MIGRATION_CHECKSUM_MISMATCH"
        assert "TAMPERED" in str(ei.value) or "modified" in str(ei.value)


def _mk(eng):
    eng.execute(
        "CREATE TABLE IF NOT EXISTS t (id TEXT PRIMARY KEY, "
        "n INTEGER NOT NULL)"
    )

