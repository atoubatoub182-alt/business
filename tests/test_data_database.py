"""Group 1+2: Database engine & connection lifecycle."""

from __future__ import annotations

import threading

import pytest

from data_utils import accounts_schema, make_engine, memory_engine, registry_with
from omar_data import (
    DataBusyError,
    DataConnectionError,
    DataError,
    DataValidationError,
    SchemaError,
    SqliteEngine,
)
from omar_data.schema import DDL


class TestDatabaseEngine:
    def test_memory_engine_executes_parameterised_query(self):
        eng = memory_engine()
        cur = eng.execute(
            "CREATE TABLE t (id TEXT PRIMARY KEY, n INTEGER)"
        )
        assert cur is not None
        eng.execute("INSERT INTO t (id, n) VALUES (?, ?)", ("a", 1))
        eng.execute("INSERT INTO t (id, n) VALUES (?, ?)", ("b", 2))
        rows = eng.query("SELECT * FROM t WHERE n > ?", (1,))
        assert rows == [{"id": "b", "n": 2}]
        eng.close()

    def test_query_one_and_none(self):
        eng = memory_engine()
        eng.execute("CREATE TABLE t (id TEXT PRIMARY KEY)")
        assert eng.query_one("SELECT * FROM t WHERE id = ?", ("x",)) is None
        eng.execute("INSERT INTO t (id) VALUES ('x')")
        row = eng.query_one("SELECT * FROM t WHERE id = ?", ("x",))
        assert row == {"id": "x"}
        eng.close()

    def test_parameters_must_not_be_string(self):
        eng = memory_engine()
        with pytest.raises(DataValidationError):
            eng.execute("SELECT 1", "not-a-sequence")  # type: ignore[arg-type]
        with pytest.raises(DataValidationError):
            eng.execute("")
        eng.close()

    def test_sql_is_never_interpolated_with_values(self):
        """Injection attempt arrives as a VALUE and stays a value."""
        eng = memory_engine()
        eng.execute("CREATE TABLE t (id TEXT PRIMARY KEY)")
        evil = "'; DROP TABLE t; --"
        eng.execute("INSERT INTO t (id) VALUES (?)", (evil,))
        rows = eng.query("SELECT id FROM t WHERE id = ?", (evil,))
        assert rows[0]["id"] == evil
        # table still exists
        assert eng.table_exists("t")
        eng.close()

    def test_integrity_error_is_typed(self):
        eng = memory_engine()
        eng.execute("CREATE TABLE t (id TEXT PRIMARY KEY)")
        eng.execute("INSERT INTO t (id) VALUES ('a')")
        from omar_data import DataIntegrityError

        with pytest.raises(DataIntegrityError):
            eng.execute("INSERT INTO t (id) VALUES ('a')")
        eng.close()

    def test_health_reports_ok_and_checks(self):
        eng = memory_engine()
        h = eng.health()
        assert h.healthy is True
        assert h.backend == "sqlite"
        assert h.checks["integrity"] == "ok"
        assert h.open_connections >= 1
        eng.close()
        h2 = eng.health()
        assert h2.healthy is False
        assert "closed" in h2.detail

    def test_integrity_check_clean(self):
        eng = memory_engine()
        assert eng.integrity_check() == []
        eng.close()

    def test_file_engine_wal_and_fk(self, tmp_path):
        eng = make_engine(tmp_path)
        h = eng.health()
        assert h.checks["wal_enabled"] is True
        assert h.checks["foreign_keys"] is True
        eng.close()

    def test_foreign_key_enforcement(self, tmp_path):
        eng = make_engine(tmp_path)
        eng.execute(
            "CREATE TABLE parent (id TEXT PRIMARY KEY)"
        )
        eng.execute(
            "CREATE TABLE child (id TEXT PRIMARY KEY, "
            "parent_id TEXT REFERENCES parent(id))"
        )
        from omar_data import DataIntegrityError

        with pytest.raises(DataIntegrityError):
            eng.execute(
                "INSERT INTO child (id, parent_id) VALUES (?, ?)",
                ("c1", "missing"),
            )
        eng.close()

    def test_unusable_path_fails_fast(self):
        with pytest.raises(DataConnectionError):
            SqliteEngine("/proc/definitely/not/here/db.sqlite3")

    def test_path_is_directory_fails_fast(self, tmp_path):
        d = tmp_path / "adir"
        d.mkdir()
        with pytest.raises(DataConnectionError):
            SqliteEngine(str(d))

    def test_closed_engine_rejects_work(self):
        eng = memory_engine()
        eng.close()
        with pytest.raises(DataConnectionError):
            eng.execute("SELECT 1")

    def test_reopen_restores_access(self, tmp_path):
        eng = make_engine(tmp_path)
        eng.execute("CREATE TABLE t (id TEXT PRIMARY KEY)")
        eng.execute("INSERT INTO t (id) VALUES ('persisted')")
        eng.close()
        eng.reopen()
        rows = eng.query("SELECT id FROM t")
        assert rows == [{"id": "persisted"}]
        eng.close()

    def test_context_manager_closes(self):
        with memory_engine() as eng:
            eng.execute("SELECT 1")
        assert eng.open_connection_count == 0


class TestConnectionLifecycle:
    def test_thread_local_connections_tracked(self, tmp_path):
        eng = make_engine(tmp_path)
        eng.execute("SELECT 1")  # main thread opens its connection
        assert eng.open_connection_count == 1  # creator thread
        seen: list[int] = []

        def worker():
            eng.execute("SELECT 1")
            seen.append(eng.open_connection_count)

        t = threading.Thread(target=worker)
        t.start()
        t.join()
        assert seen and seen[0] == 2  # worker opened its own
        eng.close()
        assert eng.open_connection_count == 0

    def test_close_closes_every_thread_connection(self, tmp_path):
        eng = make_engine(tmp_path)
        barrier = threading.Barrier(2)
        errors: list[Exception] = []

        def worker():
            try:
                eng.execute("SELECT 1")
                barrier.wait(timeout=5)
                barrier.wait(timeout=5)  # keep conn open until close()
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t = threading.Thread(target=worker)
        t.start()
        barrier.wait(timeout=5)
        eng.close()
        barrier.wait(timeout=5)
        t.join()
        assert not errors
        assert eng.open_connection_count == 0

    def test_no_connection_leak_after_many_ops(self, tmp_path):
        eng = make_engine(tmp_path)
        for _ in range(50):
            eng.execute("SELECT 1")
        assert eng.open_connection_count == 1
        eng.close()

    def test_busy_timeout_configured(self, tmp_path):
        eng = make_engine(tmp_path)
        rows = eng.query("PRAGMA busy_timeout")
        assert list(rows[0].values())[0] == 2_000
        eng.close()

    def test_double_close_is_idempotent(self, tmp_path):
        eng = make_engine(tmp_path)
        eng.close()
        eng.close()
        assert eng.open_connection_count == 0

    def test_execute_after_close_raises_typed(self, tmp_path):
        eng = make_engine(tmp_path)
        eng.close()
        with pytest.raises(DataConnectionError):
            eng.query("SELECT 1")
