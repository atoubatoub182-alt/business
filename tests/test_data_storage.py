"""Groups 9+10+11: File storage, atomic writes, path-traversal safety."""

from __future__ import annotations

import json
import os
import threading

import pytest

from omar_data import (
    DataNotFoundError,
    DataValidationError,
    FileStorageEngine,
    PathNotAllowedError,
    QuotaExceededError,
    RetentionPolicy,
    StorageError,
    sha256_of,
)


@pytest.fixture()
def store(tmp_path):
    s = FileStorageEngine(tmp_path / "storage")
    yield s
    s.close()


class TestFileStorage:
    def test_put_get_roundtrip(self, store):
        rec = store.put("finance", "doc:1", b"hello world")
        assert rec.size == 11
        assert rec.sha256 == sha256_of(b"hello world")
        assert store.get("finance", "doc:1") == b"hello world"

    def test_put_str_and_text_json_helpers(self, store):
        store.put("finance", "note", "unicode ✓", content_type="text/plain")
        assert store.get_text("finance", "note") == "unicode ✓"
        store.put("finance", "cfg", json.dumps({"a": 1}))
        assert store.get_json("finance", "cfg") == {"a": 1}

    def test_stat_exists_list(self, store):
        store.put("finance", "a", b"1")
        store.put("finance", "b", b"22")
        store.put("ops", "c", b"333")
        assert store.exists("finance", "a")
        assert not store.exists("finance", "zzz")
        st = store.stat("finance", "a")
        assert st.size == 1 and st.key == "a"
        assert [o.key for o in store.list("finance")] == ["a", "b"]
        assert [o.key for o in store.list(prefix="c")] == ["c"]
        assert len(store.list()) == 3

    def test_get_missing_raises(self, store):
        with pytest.raises(DataNotFoundError):
            store.get("finance", "ghost")
        with pytest.raises(DataNotFoundError):
            store.stat("finance", "ghost")

    def test_overwrite_updates_and_keeps_created_at(self, store):
        r1 = store.put("finance", "k", b"v1")
        r2 = store.put("finance", "k", b"v2-longer")
        assert r2.sha256 != r1.sha256
        assert r2.created_at == r1.created_at
        assert store.get("finance", "k") == b"v2-longer"
        assert store.stats().objects == 1

    def test_delete(self, store):
        store.put("finance", "k", b"v")
        assert store.delete("finance", "k") is True
        assert store.delete("finance", "k") is False
        assert not store.exists("finance", "k")
        with pytest.raises(DataNotFoundError):
            store.get("finance", "k")

    def test_delete_namespace(self, store):
        for i in range(5):
            store.put("finance", f"k{i}", b"x")
        store.put("ops", "keep", b"y")
        assert store.delete_namespace("finance") == 5
        assert store.list("finance") == []
        assert len(store.list("ops")) == 1

    def test_metadata_roundtrip(self, store):
        store.put(
            "finance", "report", b"data",
            content_type="application/json",
            metadata={"period": "2026-Q4", "rows": 10},
        )
        st = store.stat("finance", "report")
        assert st.content_type == "application/json"
        assert st.metadata["period"] == "2026-Q4"

    def test_stats(self, store):
        store.put("finance", "a", b"x" * 100)
        store.put("ops", "b", b"y" * 50)
        st = store.stats()
        assert st.objects == 2
        assert st.total_bytes == 150
        assert st.namespaces == 2

    def test_read_stream(self, store):
        payload = os.urandom(3_000_000)  # 3 MB
        store.put("finance", "big", payload)
        chunks = list(store.read_stream("finance", "big"))
        assert b"".join(chunks) == payload
        assert len(chunks) >= 3

    def test_read_stream_missing(self, store):
        with pytest.raises(DataNotFoundError):
            list(store.read_stream("finance", "ghost"))

    def test_verify_clean_and_detects_corruption(self, store, tmp_path):
        store.put("finance", "a", b"content-a")
        store.put("finance", "b", b"content-b")
        assert store.verify() == []
        # corrupt one blob on disk
        blob_path, _ = store._paths("finance", "a")
        blob_path.write_bytes(b"tampered!")
        problems = store.verify()
        assert len(problems) == 1
        assert problems[0]["type"] == "checksum_mismatch"
        # read path also refuses the corrupt asset
        with pytest.raises(StorageError) as exc:
            store.get("finance", "a")
        assert exc.value.code == "STORAGE_CORRUPT"

    def test_verify_missing_blob(self, store):
        store.put("finance", "a", b"content")
        blob_path, _ = store._paths("finance", "a")
        blob_path.unlink()
        problems = store.verify()
        assert problems[0]["type"] == "missing_blob"

    def test_index_rebuilds_from_disk(self, tmp_path):
        root = tmp_path / "storage"
        s1 = FileStorageEngine(root)
        s1.put("finance", "persisted", b"data-v1")
        s1.close()  # drops in-memory index
        s2 = FileStorageEngine(root)
        assert s2.exists("finance", "persisted")
        assert s2.get("finance", "persisted") == b"data-v1"
        s2.close()

    def test_same_key_different_namespaces_isolated(self, store):
        store.put("finance", "shared", b"finance-data")
        store.put("ops", "shared", b"ops-data")
        assert store.get("finance", "shared") == b"finance-data"
        assert store.get("ops", "shared") == b"ops-data"

    def test_invalid_namespace_rejected(self, store):
        from omar_data import NamespaceError

        with pytest.raises(NamespaceError):
            store.put("Bad NS", "k", b"v")
        with pytest.raises(NamespaceError):
            store.get("", "k")

    def test_invalid_key_rejected(self, store):
        with pytest.raises(DataValidationError):
            store.put("finance", "", b"v")
        with pytest.raises(DataValidationError):
            store.put("finance", "k" * 600, b"v")

    def test_bad_data_type_rejected(self, store):
        with pytest.raises(DataValidationError):
            store.put("finance", "k", 12345)  # type: ignore[arg-type]

    def test_export_manifest_deterministic(self, store):
        store.put("finance", "a", b"1")
        store.put("finance", "b", b"22")
        m1 = store.export_manifest("finance")
        m2 = store.export_manifest("finance")
        assert m1["manifest_sha256"] == m2["manifest_sha256"]
        assert m1["count"] == 2
        assert m1["total_bytes"] == 3

    def test_restore_asset_verifies_checksum(self, store):
        data = b"original"
        digest = sha256_of(data)
        store.restore_asset("finance", "k", data, expected_sha256=digest)
        assert store.get("finance", "k") == data
        with pytest.raises(StorageError):
            store.restore_asset(
                "finance", "k2", b"evil", expected_sha256=digest
            )
        assert not store.exists("finance", "k2")


class TestQuotas:
    def test_global_quota_blocks_oversized_put(self, tmp_path):
        s = FileStorageEngine(tmp_path / "q", quota_bytes=1000)
        s.put("finance", "a", b"x" * 600)
        with pytest.raises(QuotaExceededError):
            s.put("finance", "b", b"y" * 600)
        # replacing within quota still allowed (old bytes reclaimed)
        s.put("finance", "a", b"x" * 900)
        assert s.stats().total_bytes == 900
        s.close()

    def test_namespace_quota(self, tmp_path):
        s = FileStorageEngine(tmp_path / "q")
        s.set_namespace_quota("finance", 500)
        s.put("finance", "a", b"x" * 400)
        with pytest.raises(QuotaExceededError) as exc:
            s.put("finance", "b", b"y" * 200)
        assert exc.value.context["namespace"] == "finance"
        # other namespace unaffected
        s.put("ops", "c", b"z" * 400)
        s.close()

    def test_quota_from_constructor(self, tmp_path):
        s = FileStorageEngine(
            tmp_path / "q", namespace_quotas={"finance": 10}
        )
        s.put("finance", "a", b"12345")
        with pytest.raises(QuotaExceededError):
            s.put("finance", "b", b"123456")
        s.close()

    def test_set_quota_runtime(self, tmp_path):
        s = FileStorageEngine(tmp_path / "q")
        s.put("finance", "a", b"x" * 100)
        s.set_quota(50)
        with pytest.raises(QuotaExceededError):
            s.put("finance", "b", b"y")
        s.set_quota(None)  # lift
        s.put("finance", "b", b"y")
        s.close()


class TestAtomicWrites:
    def test_crash_mid_write_keeps_old_content(self, store, monkeypatch):
        """os.replace fails -> old asset intact, no partial visible."""
        store.put("finance", "k", b"old-version")

        real_replace = os.replace

        def failing_replace(src, dst):  # noqa: ANN001
            if str(dst).endswith(".blob"):
                raise OSError("simulated crash during rename")
            return real_replace(src, dst)

        monkeypatch.setattr(os, "replace", failing_replace)
        with pytest.raises(StorageError):
            store.put("finance", "k", b"new-version")
        monkeypatch.undo()

        # old content fully intact and still verifiable
        assert store.get("finance", "k") == b"old-version"
        assert store.verify() == []

    def test_no_partial_file_visible_after_failed_write(
        self, store, monkeypatch
    ):
        store.put("finance", "old", b"v1")
        real_replace = os.replace

        def failing_replace(src, dst):  # noqa: ANN001
            raise OSError("crash")

        monkeypatch.setattr(os, "replace", failing_replace)
        with pytest.raises(StorageError):
            store.put("finance", "fresh", b"never-seen")
        monkeypatch.undo()
        assert not store.exists("finance", "fresh")
        # no stray temp part files left in the namespace dir
        blob_dir = store._paths("finance", "fresh")[0].parent
        strays = list(blob_dir.glob(".w-*.part")) if blob_dir.exists() else []
        assert strays == []

    def test_temp_cleanup_removes_stale_parts(self, store):
        blob_dir = store.root / "finance" / "ab"
        blob_dir.mkdir(parents=True, exist_ok=True)
        stale = blob_dir / ".w-stale.part"
        stale.write_bytes(b"leftover")
        # make it old
        os.utime(stale, (0, 0))
        n = store.cleanup_temp(max_age_seconds=60)
        assert n >= 1
        assert not stale.exists()

    def test_atomic_write_leaves_no_temp_on_success(self, store):
        store.put("finance", "k", b"v")
        strays = list(store.root.rglob(".w-*.part"))
        assert strays == []

    def test_concurrent_puts_same_key_consistent(self, store):
        """Writers race on one key: readers always see a complete
        version (never a mix of both)."""
        errors: list[Exception] = []

        def worker(tag: bytes) -> None:
            try:
                for i in range(10):
                    store.put("finance", "hot", tag * 100)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(b"A",)),
            threading.Thread(target=worker, args=(b"B",)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors
        final = store.get("finance", "hot")
        # a complete version of one writer — same byte repeated
        assert final in (b"A" * 100, b"B" * 100)
        assert store.verify() == []


class TestPathTraversal:
    def test_key_with_dotdot_rejected(self, store):
        with pytest.raises(PathNotAllowedError):
            store.put("finance", "../escape", b"v")
        with pytest.raises(PathNotAllowedError):
            store.put("finance", "a/../../b", b"v")
        with pytest.raises(PathNotAllowedError):
            store.put("finance", "..", b"v")

    def test_absolute_key_rejected(self, store):
        with pytest.raises(PathNotAllowedError):
            store.put("finance", "/etc/passwd", b"v")
        with pytest.raises(PathNotAllowedError):
            store.put("finance", "\\windows\\system32", b"v")

    def test_nul_byte_key_rejected(self, store):
        with pytest.raises(PathNotAllowedError):
            store.put("finance", "a\x00b", b"v")

    def test_backslash_dotdot_rejected(self, store):
        with pytest.raises(PathNotAllowedError):
            store.put("finance", "a\\..\\b", b"v")

    def test_nothing_written_outside_root(self, store, tmp_path):
        outside_before = set(tmp_path.rglob("*"))
        for key in ("../x", "/abs", "..", "a/../b"):
            try:
                store.put("finance", key, b"v")
            except (PathNotAllowedError, DataValidationError):
                pass
        outside_after = {
            p for p in tmp_path.rglob("*") if "storage" not in p.parts
        }
        assert outside_after == {
            p for p in outside_before if "storage" not in p.parts
        }

    def test_files_land_under_namespace_dirs(self, store):
        store.put("finance", "k", b"v")
        blob, meta = store._paths("finance", "k")
        assert blob.exists() and meta.exists()
        assert blob.parts[-4] == "finance"
        assert str(blob).startswith(str(store.root))

    def test_safe_join_blocks_escape(self):
        from omar_data.security import safe_join

        root = "/tmp/base"
        assert str(safe_join(root, "a", "b")) == "/tmp/base/a/b"
        with pytest.raises(PathNotAllowedError):
            safe_join(root, "..")
        with pytest.raises(PathNotAllowedError):
            safe_join(root, "a/../../b")
        with pytest.raises(PathNotAllowedError):
            safe_join(root, "/etc")


class TestRetention:
    def test_age_based_cleanup(self, tmp_path):
        s = FileStorageEngine(tmp_path / "r")
        s.put("finance", "old", b"x")
        s.put("finance", "new", b"y")
        # age the first asset (updated_at in metadata drives policy)
        blob, meta_path = s._paths("finance", "old")
        os.utime(blob, (0, 0))
        raw = json.loads(meta_path.read_text())
        raw["updated_at"] = "2020-01-01T00:00:00+00:00"
        meta_path.write_text(json.dumps(raw))
        s._index = None  # force re-read
        removed = s.enforce_retention(
            RetentionPolicy(max_age_seconds=3600, min_age_keep_seconds=0)
        )
        assert ("finance", "old") in removed
        assert s.exists("finance", "new")
        s.close()

    def test_size_based_cleanup(self, tmp_path):
        s = FileStorageEngine(tmp_path / "r")
        for i in range(5):
            s.put("finance", f"k{i}", b"x" * 100)
        removed = s.enforce_retention(
            RetentionPolicy(max_total_bytes=250, min_age_keep_seconds=0)
        )
        assert len(removed) == 3
        assert s.stats().total_bytes <= 250
        s.close()

    def test_min_age_protects_fresh_writes(self, tmp_path):
        s = FileStorageEngine(tmp_path / "r")
        s.put("finance", "fresh", b"x")
        removed = s.enforce_retention(
            RetentionPolicy(max_age_seconds=0, min_age_keep_seconds=3600)
        )
        assert removed == []
        assert s.exists("finance", "fresh")
        s.close()

    def test_policy_from_config(self):
        p = RetentionPolicy.from_config(
            {"max_age_seconds": 10, "max_total_bytes": 99,
             "min_age_keep_seconds": 1}
        )
        assert p.max_age_seconds == 10
        assert p.max_total_bytes == 99
        assert p.min_age_keep_seconds == 1
