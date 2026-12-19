"""Groups 20+21: Backup & restore — created, verified, and actually
restored in a separate environment (the live DB is never replaced)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from data_utils import accounts_schema, make_engine, registry_with
from omar_data import (
    BackupError,
    BackupManager,
    FileStorageEngine,
    RestoreError,
    SchemaRegistry,
    sha256_of,
)


@pytest.fixture()
def env(tmp_path):
    """A populated database + storage, and a manager over them."""
    eng = make_engine(tmp_path, name="live.sqlite3")
    schema = accounts_schema()
    reg = registry_with(schema, engine=eng)
    for i in range(50):
        eng.execute(
            "INSERT INTO accounts (id, namespace, name, balance, "
            "version) VALUES (?, 'finance', ?, ?, 0)",
            (f"a{i}", f"Account {i}", str(i)),
        )
    storage = FileStorageEngine(tmp_path / "storage")
    for i in range(10):
        storage.put("finance", f"doc{i}", b"content-" * (i + 1))
    manager = BackupManager(
        eng, storage=storage, registry=reg,
        backup_dir=tmp_path / "backups", keep=3,
    )
    yield {
        "eng": eng, "storage": storage, "manager": manager,
        "schema": schema, "tmp": tmp_path,
    }
    storage.close()
    eng.close()


class TestDatabaseBackup:
    def test_backup_creates_verified_manifest(self, env):
        info = env["manager"].backup_database(label="nightly")
        assert info.manifest.kind == "database"
        assert info.manifest.sha256
        assert info.manifest.size_bytes > 0
        assert info.manifest.row_counts["accounts"] == 50
        assert "accounts" in info.manifest.schema_snapshot
        assert info.path.exists()
        assert (info.path / "manifest.json").exists()
        assert (info.path / "data.sqlite3").exists()

    def test_backup_passes_verification(self, env):
        info = env["manager"].backup_database()
        assert env["manager"].verify_backup(info) == []

    def test_backup_checksum_matches_file(self, env):
        info = env["manager"].backup_database()
        data = info.data_path
        assert sha256_of(data.read_bytes()) == info.manifest.sha256

    def test_backup_consistent_under_active_writes(self, env):
        """sqlite online backup API: snapshot is a consistent cut."""
        info = env["manager"].backup_database()
        # write MORE data after the backup
        for i in range(50, 60):
            env["eng"].execute(
                "INSERT INTO accounts (id, namespace, name, version) "
                "VALUES (?, 'finance', ?, 0)",
                (f"a{i}", f"Late {i}"),
            )
        probe = sqlite3.connect(str(info.data_path))
        try:
            n = probe.execute(
                "SELECT COUNT(*) FROM accounts"
            ).fetchone()[0]
        finally:
            probe.close()
        assert n == 50  # backup has the cut as-of its creation
        assert env["eng"].query(
            "SELECT COUNT(*) c FROM accounts"
        )[0]["c"] == 60

    def test_backup_of_memory_engine(self, tmp_path):
        from omar_data import SqliteEngine

        eng = SqliteEngine(":memory:")
        eng.execute(
            "CREATE TABLE t (id TEXT PRIMARY KEY, namespace TEXT)"
        )
        eng.execute("INSERT INTO t VALUES ('x', 'finance')")
        m = BackupManager(eng, backup_dir=tmp_path / "baks")
        info = m.backup_database()
        assert info.manifest.row_counts["t"] == 1
        eng.close()

    def test_list_backups_newest_first(self, env):
        b1 = env["manager"].backup_database(label="one")
        b2 = env["manager"].backup_database(label="two")
        listed = env["manager"].list_backups(kind="database")
        assert len(listed) == 2
        assert listed[0].manifest.backup_id == b2.manifest.backup_id
        assert listed[1].manifest.backup_id == b1.manifest.backup_id

    def test_retention_keeps_last_n(self, env):
        for i in range(5):
            env["manager"].backup_database(label=str(i))
        listed = env["manager"].list_backups(kind="database")
        assert len(listed) == 3  # keep=3
        # explicit prune is a no-op after automatic pruning
        assert env["manager"].prune() == 0

    def test_failed_backup_leaves_no_partial_dir(self, env, monkeypatch):
        """Crash during backup -> temp cleaned, no final artifact."""
        from omar_data import database as db_mod

        def boom(self, dest):  # noqa: ANN001
            raise RuntimeError("disk died mid-backup")

        monkeypatch.setattr(
            type(env["eng"]), "backup_to", boom
        )
        with pytest.raises(BackupError):
            env["manager"].backup_database(label="doomed")
        monkeypatch.undo()
        leftovers = [
            d for d in env["manager"].backup_dir.iterdir()
            if d.name.startswith(".") or "doomed" in d.name
        ]
        assert leftovers == []
        # a subsequent backup still works
        ok = env["manager"].backup_database(label="after")
        assert env["manager"].verify_backup(ok) == []

    def test_non_sqlite_backend_refused(self, tmp_path):
        from omar_data import PostgresEngine

        pg = PostgresEngine("postgresql://localhost/db")
        m = BackupManager(pg, backup_dir=tmp_path / "baks")
        with pytest.raises(BackupError):
            m.backup_database()
        pg.close()

    def test_keep_must_be_positive(self, tmp_path):
        eng = make_engine(tmp_path)
        with pytest.raises(BackupError):
            BackupManager(eng, backup_dir=tmp_path / "b", keep=0)
        eng.close()


class TestRestore:
    def test_restore_into_separate_environment(self, env, tmp_path):
        info = env["manager"].backup_database()
        target = tmp_path / "restored" / "restored.sqlite3"
        result = env["manager"].restore_database(
            info, target_path=target
        )
        assert result["verified"] is True
        assert result["restored"] is True
        assert result["row_counts"]["accounts"] == 50

        # open the RESTORED copy independently and check the data
        probe = sqlite3.connect(str(target))
        try:
            rows = probe.execute(
                "SELECT id, name FROM accounts ORDER BY id LIMIT 3"
            ).fetchall()
        finally:
            probe.close()
        assert rows[0][0] == "a0"
        assert rows[0][1] == "Account 0"

    def test_live_database_untouched_by_restore(self, env, tmp_path):
        """Restore must never replace the original database."""
        info = env["manager"].backup_database()
        live_hash_before = sha256_of(
            (env["tmp"] / "live.sqlite3").read_bytes()
        )
        # add data AFTER backup so states diverge
        env["eng"].execute(
            "INSERT INTO accounts (id, namespace, name, version) "
            "VALUES ('post', 'finance', 'Post-backup', 0)"
        )
        env["manager"].restore_database(
            info, target_path=tmp_path / "restored.sqlite3"
        )
        live_hash_after = sha256_of(
            (env["tmp"] / "live.sqlite3").read_bytes()
        )
        # WAL may change the file bytes, but the live ROWS must be the
        # post-backup state — restore wrote elsewhere
        assert env["eng"].query(
            "SELECT COUNT(*) c FROM accounts"
        )[0]["c"] == 51
        assert env["eng"].query_one(
            "SELECT id FROM accounts WHERE id = 'post'"
        ) == {"id": "post"}
        # and the restored copy has only the 50
        probe = sqlite3.connect(str(tmp_path / "restored.sqlite3"))
        try:
            n = probe.execute(
                "SELECT COUNT(*) FROM accounts"
            ).fetchone()[0]
        finally:
            probe.close()
        assert n == 50
        assert live_hash_before  # sanity: file exists

    def test_restore_refuses_existing_target(self, env, tmp_path):
        info = env["manager"].backup_database()
        target = tmp_path / "exists.sqlite3"
        target.write_bytes(b"occupied")
        with pytest.raises(RestoreError):
            env["manager"].restore_database(info, target_path=target)
        assert target.read_bytes() == b"occupied"  # untouched

    def test_restore_verifies_checksum_first(self, env, tmp_path):
        info = env["manager"].backup_database()
        # tamper with the backup file
        data = info.data_path
        blob = bytearray(data.read_bytes())
        blob[len(blob) // 2] ^= 0xFF
        data.write_bytes(bytes(blob))
        problems = env["manager"].verify_backup(info)
        assert any("checksum" in p for p in problems)
        target = tmp_path / "never.sqlite3"
        with pytest.raises(RestoreError):
            env["manager"].restore_database(info, target_path=target)
        assert not target.exists()  # refused BEFORE writing

    def test_verify_only_mode(self, env, tmp_path):
        info = env["manager"].backup_database()
        result = env["manager"].restore_database(
            info, target_path=tmp_path / "x.sqlite3",
            verify_only=True,
        )
        assert result["verified"] is True
        assert result["restored"] is False
        assert not (tmp_path / "x.sqlite3").exists()

    def test_restore_row_count_mismatch_detected(
        self, env, tmp_path
    ):
        info = env["manager"].backup_database()
        # delete a row from the backup copy post-hoc
        probe = sqlite3.connect(str(info.data_path))
        probe.execute("DELETE FROM accounts WHERE id = 'a0'")
        probe.commit()
        probe.close()
        # manifest now disagrees with the file
        problems = env["manager"].verify_backup(info)
        assert any("row count" in p for p in problems)
        with pytest.raises(RestoreError):
            env["manager"].restore_database(
                info, target_path=tmp_path / "bad.sqlite3"
            )

    def test_wrong_backup_kind_refused(self, env, tmp_path):
        sinfo = env["manager"].backup_storage()
        with pytest.raises(RestoreError):
            env["manager"].restore_database(
                sinfo, target_path=tmp_path / "x.sqlite3"
            )


class TestStorageBackup:
    def test_storage_backup_and_restore(self, env, tmp_path):
        info = env["manager"].backup_storage(label="assets")
        assert info.manifest.kind == "storage"
        assert info.manifest.storage_manifest["count"] == 10
        assert env["manager"].verify_backup(info) == []

        # restore into a BRAND NEW storage root
        target = FileStorageEngine(tmp_path / "restored-storage")
        result = env["manager"].restore_storage(info, target=target)
        assert result["restored"] == 10
        for i in range(10):
            assert target.get("finance", f"doc{i}") == (
                b"content-" * (i + 1)
            )
        assert target.verify() == []
        target.close()

    def test_storage_backup_manifest_checksum(self, env):
        info = env["manager"].backup_storage()
        m = info.manifest
        assert m.sha256
        entries = m.storage_manifest["objects"]
        assert entries == sorted(
            entries, key=lambda e: (e["namespace"], e["key"])
        )

    def test_storage_backup_detects_corrupt_copy(
        self, env, tmp_path, monkeypatch
    ):
        info = env["manager"].backup_storage()
        # tamper one stored blob in the backup
        blobs = list((info.path / "blobs").rglob("*.blob"))
        assert blobs
        blobs[0].write_bytes(b"corrupted")
        problems = env["manager"].verify_backup(info)
        assert problems
        target = FileStorageEngine(tmp_path / "rs")
        with pytest.raises(RestoreError):
            env["manager"].restore_storage(info, target=target)
        target.close()

    def test_storage_backup_without_storage_refused(
        self, tmp_path
    ):
        eng = make_engine(tmp_path)
        m = BackupManager(eng, backup_dir=tmp_path / "b")
        with pytest.raises(BackupError):
            m.backup_storage()
        eng.close()

    def test_restore_wrong_kind_refused(self, env, tmp_path):
        dinfo = env["manager"].backup_database()
        target = FileStorageEngine(tmp_path / "rs2")
        with pytest.raises(RestoreError):
            env["manager"].restore_storage(dinfo, target=target)
        target.close()


class TestBackupFailureHandling:
    def test_backup_dir_created_lazily(self, tmp_path):
        eng = make_engine(tmp_path)
        target = tmp_path / "nested" / "deep" / "baks"
        m = BackupManager(eng, backup_dir=target)
        assert target.is_dir()
        eng.close()

    def test_corrupt_manifest_detected(self, env, tmp_path):
        info = env["manager"].backup_database()
        (info.path / "manifest.json").write_text("not json")
        problems = env["manager"].verify_backup(info)
        assert problems and "manifest unreadable" in problems[0]
        with pytest.raises(RestoreError):
            env["manager"].restore_database(
                info, target_path=tmp_path / "x.sqlite3"
            )

    def test_missing_data_file_detected(self, env, tmp_path):
        info = env["manager"].backup_database()
        info.data_path.unlink()
        problems = env["manager"].verify_backup(info)
        assert "data file missing" in problems
        with pytest.raises(RestoreError):
            env["manager"].restore_database(
                info, target_path=tmp_path / "y.sqlite3"
            )

    def test_backup_events_emitted(self, tmp_path):
        events: list[tuple[str, dict]] = []
        eng = make_engine(tmp_path)
        m = BackupManager(
            eng, backup_dir=tmp_path / "b",
            emit=lambda t, p: events.append((t, dict(p))),
        )
        m.backup_database()
        assert any(t == "data.backup.created" for t, _ in events)
        eng.close()
