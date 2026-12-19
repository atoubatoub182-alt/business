"""Groups 22+23: Data security & isolation, resource limits."""

from __future__ import annotations

import os
import stat

import pytest

from data_utils import accounts_schema, make_engine, registry_with
from omar_data import (
    DataClassification,
    DataLimitError,
    DataValidationError,
    FileStorageEngine,
    NamespaceError,
    NamespaceGuard,
    Repository,
    ResourceLimits,
    assert_namespace_access,
    classify_field,
    classify_payload,
    contains_secret_payload,
    is_sensitive_field,
    redact_payload,
    safe_join,
    secure_tempfile,
)
from omar_data.security import secure_tempdir


class TestNamespaceIsolation:
    def test_valid_namespaces(self):
        for ns in ("finance", "finance.instruments", "a", "x1.y2"):
            assert assert_namespace_access(ns, ns) == ns

    def test_child_namespace_allowed(self):
        assert (
            assert_namespace_access("finance", "finance.instruments")
            == "finance.instruments"
        )

    def test_sibling_namespace_denied(self):
        with pytest.raises(NamespaceError):
            assert_namespace_access("finance", "treasury")

    def test_prefix_confusion_denied(self):
        """'financex' must NOT pass the 'finance' boundary."""
        with pytest.raises(NamespaceError):
            assert_namespace_access("finance", "financex")

    def test_parent_cannot_read_child_via_guard_child_to_parent(self):
        with pytest.raises(NamespaceError):
            assert_namespace_access("finance.instruments", "finance")

    def test_invalid_namespace_shapes(self):
        for bad in ("", "Finance", "has space", "x" * 200,
                    ".leading", "a..b", "a/b"):
            with pytest.raises(NamespaceError):
                assert_namespace_access("finance", bad)

    def test_guard_records_denials(self):
        g = NamespaceGuard(granted="finance", actor="analyst-1")
        g.check("finance.instruments")  # allowed
        with pytest.raises(NamespaceError):
            g.check("treasury")
        assert len(g.denials) == 1
        assert g.denials[0]["requested"] == "treasury"
        assert g.denials[0]["actor"] == "analyst-1"

    def test_repository_cannot_read_other_namespace(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        fin = Repository(eng, schema, namespace="finance")
        ops = Repository(eng, schema, namespace="ops")
        fin.insert({"id": "shared-id", "name": "Finance row"})
        # the SAME pk in another namespace simply does not exist here
        assert ops.get("shared-id") is None
        assert fin.get("shared-id") is not None
        # ops inserting its own row with same pk is fine
        ops.insert({"id": "shared-id", "name": "Ops row"})
        assert fin.get("shared-id")["name"] == "Finance row"
        assert ops.get("shared-id")["name"] == "Ops row"
        eng.close()

    def test_repository_list_scoped(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        fin = Repository(eng, schema, namespace="finance")
        ops = Repository(eng, schema, namespace="ops")
        fin.insert({"id": "f1", "name": "F"})
        ops.insert({"id": "o1", "name": "O"})
        assert [r["id"] for r in fin.list()] == ["f1"]
        assert [r["id"] for r in ops.list()] == ["o1"]
        eng.close()

    def test_update_cross_namespace_is_noop(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        fin = Repository(eng, schema, namespace="finance")
        ops = Repository(eng, schema, namespace="ops")
        fin.insert({"id": "a1", "name": "F", "version": 0})
        from omar_data import RowNotFound

        with pytest.raises(RowNotFound):
            ops.update("a1", {"name": "hijacked"})
        assert fin.get("a1")["name"] == "F"
        eng.close()

    def test_delete_cross_namespace_is_noop(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        fin = Repository(eng, schema, namespace="finance")
        ops = Repository(eng, schema, namespace="ops")
        fin.insert({"id": "a1", "name": "F"})
        assert ops.delete("a1", force=True) is False
        assert fin.get("a1") is not None
        eng.close()

    def test_storage_namespace_isolation(self, tmp_path):
        s = FileStorageEngine(tmp_path / "store")
        s.put("finance", "key", b"finance-only")
        with pytest.raises(Exception):
            s.get("ops", "key")  # different namespace -> not found
        s.close()


class TestClassificationAndRedaction:
    def test_sensitive_field_names(self):
        for name in ("api_key", "password", "secret_token",
                     "authorization", "private_key", "card_number",
                     "cvv", "pin_code", "ssn"):
            assert is_sensitive_field(name), name
            assert classify_field(name) == DataClassification.SECRET

    def test_classification_tiers(self):
        assert classify_field("id") == DataClassification.PUBLIC
        assert classify_field("created_at") == DataClassification.PUBLIC
        assert classify_field("email") == DataClassification.CONFIDENTIAL
        assert classify_field("balance") == DataClassification.INTERNAL
        assert classify_field("api_key") == DataClassification.SECRET

    def test_payload_classification_highest_wins(self):
        assert classify_payload(
            {"id": "1", "api_key": "sk-x"}
        ) == DataClassification.SECRET
        assert classify_payload(
            {"id": "1", "email": "a@b.c"}
        ) == DataClassification.CONFIDENTIAL
        assert classify_payload({"id": "1"}) == DataClassification.PUBLIC

    def test_redact_payload_uses_ai_redaction(self):
        """One redaction implementation (omar_ai) shared by both
        layers — a registered secret never appears in output."""
        from omar_ai.redaction import register_secret

        register_secret("super-secret-value-42")
        out = redact_payload(
            {"note": "key is super-secret-value-42", "n": 1}
        )
        assert "super-secret-value-42" not in str(out)
        assert contains_secret_payload(
            {"api_key": "sk-live-abcdefghijklmnop"}
        )

    def test_audit_events_are_redacted_on_emit(self, tmp_path):
        """Emit path passes payloads through redaction — a registered
        secret never reaches the EventBus."""
        from omar_ai.redaction import register_secret
        from omar_data import ProvenanceStore

        register_secret("audit-secret-token-xyz")
        seen: list[dict] = []
        eng = make_engine(tmp_path)
        p = ProvenanceStore(
            eng, emit=lambda t, pl: seen.append(dict(pl))
        )
        p.audit(
            "x", namespace="finance",
            details={"note": "value audit-secret-token-xyz"},
        )
        eng.close()
        assert seen
        assert "audit-secret-token-xyz" not in str(seen)


class TestSecureTempFiles:
    def test_secure_tempfile_permissions(self, tmp_path):
        fd, path = secure_tempfile(directory=tmp_path)
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode)
            assert mode == 0o600
        finally:
            os.close(fd)
            os.unlink(path)

    def test_secure_tempdir_permissions(self, tmp_path):
        path = secure_tempdir(directory=tmp_path)
        try:
            mode = stat.S_IMODE(os.stat(path).st_mode)
            assert mode == 0o700
        finally:
            os.rmdir(path)

    def test_tempfile_lands_in_requested_dir(self, tmp_path):
        fd, path = secure_tempfile(directory=tmp_path)
        try:
            assert os.path.dirname(path) == str(tmp_path)
        finally:
            os.close(fd)
            os.unlink(path)


class TestResourceLimits:
    def test_page_size_limit(self):
        lim = ResourceLimits(max_page_size=100)
        assert lim.check_page_size(100) == 100
        with pytest.raises(DataLimitError):
            lim.check_page_size(101)

    def test_blob_size_limit(self):
        lim = ResourceLimits(max_blob_bytes=1024)
        assert lim.check_blob_size(1024) == 1024
        with pytest.raises(DataLimitError):
            lim.check_blob_size(1025)

    def test_row_count_limit(self):
        lim = ResourceLimits(max_rows_per_statement=10)
        with pytest.raises(DataLimitError):
            lim.check_row_count(11)

    def test_vector_dimension_limit(self):
        lim = ResourceLimits(max_vector_dimension=64)
        with pytest.raises(DataLimitError):
            lim.check_vector_dim(65)

    def test_from_config(self):
        lim = ResourceLimits.from_config(
            {"max_page_size": 5, "max_blob_bytes": 10,
             "max_storage_bytes": 1000}
        )
        assert lim.max_page_size == 5
        assert lim.max_blob_bytes == 10
        assert lim.max_storage_bytes == 1000
        assert lim.max_rows_per_statement == 10_000  # conservative default

    def test_repository_enforces_page_limit(self, tmp_path):
        from omar_data import PageRequest

        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(
            eng, schema, namespace="finance",
            limits=ResourceLimits(max_page_size=10),
        )
        with pytest.raises(DataLimitError):
            repo.page(PageRequest(limit=50))
        with pytest.raises(DataLimitError):
            repo.list(limit=50)
        eng.close()

    def test_repository_enforces_bulk_limit(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(
            eng, schema, namespace="finance",
            limits=ResourceLimits(max_rows_per_statement=5),
        )
        with pytest.raises(DataLimitError):
            repo.insert_many(
                [{"id": f"a{i}", "name": "n"} for i in range(6)]
            )
        assert repo.count() == 0  # rejected before any write
        eng.close()

    def test_storage_quota_as_resource_limit(self, tmp_path):
        from omar_data import QuotaExceededError

        s = FileStorageEngine(tmp_path / "q", quota_bytes=100)
        s.put("finance", "a", b"x" * 60)
        with pytest.raises(QuotaExceededError):
            s.put("finance", "b", b"y" * 60)
        s.close()

    def test_storage_rejects_oversized_blob_via_limit(self, tmp_path):
        from omar_data import QuotaExceededError

        # blob larger than the entire quota never lands on disk
        s = FileStorageEngine(tmp_path / "q", quota_bytes=10)
        with pytest.raises(QuotaExceededError):
            s.put("finance", "big", b"x" * 100)
        assert s.stats().objects == 0
        s.close()


class TestSafePathAndPermissions:
    def test_safe_join_happy_path(self, tmp_path):
        p = safe_join(tmp_path, "a", "b.txt")
        assert str(p).startswith(str(tmp_path.resolve()))

    def test_safe_join_rejects_escape(self, tmp_path):
        for part in ("..", "a/../..", "/etc", "a\\..\\b", "a\x00b"):
            with pytest.raises(Exception):
                safe_join(tmp_path, part)

    def test_storage_root_permissions_checked(self, tmp_path):
        """Storage only operates under its resolved root."""
        s = FileStorageEngine(tmp_path / "store")
        # everything written is inside the root
        s.put("finance", "k", b"v")
        for p in s.root.rglob("*"):
            assert str(p.resolve()).startswith(str(s.root.resolve()))
        s.close()

    def test_table_name_validation_blocks_sql_injection(self):
        from omar_data import DDL

        for evil in (
            'users"; DROP TABLE accounts; --',
            "accounts; DELETE FROM accounts",
            "accounts--",
        ):
            with pytest.raises(DataValidationError):
                DDL.drop_table(evil)

    def test_column_name_validation_blocks_injection(self):
        from omar_data import FilterSpec

        with pytest.raises(DataValidationError):
            FilterSpec("1=1 OR secret=1", "eq", 1)
        with pytest.raises(DataValidationError):
            FilterSpec("name; DROP TABLE t", "eq", 1)
