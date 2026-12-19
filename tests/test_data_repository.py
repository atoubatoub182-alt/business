"""Group 5: Repository layer — CRUD, bulk, pagination, filter/sort,
optimistic concurrency, soft delete, error consistency."""

from __future__ import annotations

import pytest

from data_utils import accounts_schema, make_engine, registry_with
from omar_data import (
    DataConflictError,
    DataIntegrityError,
    DataNotFoundError,
    DataValidationError,
    FilterOp,
    FilterSpec,
    PageRequest,
    Repository,
    RowNotFound,
    SortSpec,
)


@pytest.fixture()
def repo(tmp_path):
    eng = make_engine(tmp_path)
    schema = accounts_schema()
    registry_with(schema, engine=eng)
    r = Repository(eng, schema, namespace="finance")
    yield r
    eng.close()


class TestCrud:
    def test_insert_and_get(self, repo):
        row = repo.insert({"id": "a1", "name": "Cash", "balance": "10.00"})
        assert row["id"] == "a1"
        assert row["namespace"] == "finance"  # stamped, not caller-set
        assert row["version"] == 0
        assert repo.get("a1")["name"] == "Cash"

    def test_insert_rejects_caller_namespace(self, repo):
        row = repo.insert(
            {"id": "a1", "name": "X", "namespace": "evil"}
        )
        assert row["namespace"] == "finance"

    def test_insert_requires_pk_and_required(self, repo):
        with pytest.raises(DataValidationError):
            repo.insert({"name": "no pk"})
        with pytest.raises(DataValidationError):
            repo.insert({"id": "a2"})  # name NOT NULL missing

    def test_insert_rejects_unknown_column(self, repo):
        with pytest.raises(DataValidationError) as exc:
            repo.insert({"id": "a", "name": "n", "bogus": 1})
        assert "bogus" in (exc.value.context or {}).get("unknown", [])

    def test_type_checking_on_insert(self, repo):
        with pytest.raises(DataValidationError):
            repo.insert({"id": "a", "name": "n", "active": "not-int"})
        with pytest.raises(DataValidationError):
            repo.insert({"id": "a", "name": 123})  # TEXT column

    def test_get_missing_returns_none_and_raise_variant(self, repo):
        assert repo.get("nope") is None
        with pytest.raises(DataNotFoundError):
            repo.get_or_raise("nope")
        assert repo.exists("nope") is False

    def test_update_partial(self, repo):
        repo.insert({"id": "a1", "name": "Cash", "balance": "1.00"})
        updated = repo.update("a1", {"balance": "2.00"})
        assert updated["balance"] == "2.00"
        assert updated["name"] == "Cash"

    def test_update_missing_raises(self, repo):
        with pytest.raises(RowNotFound):
            repo.update("ghost", {"name": "x"})

    def test_update_rejects_pk_change(self, repo):
        repo.insert({"id": "a1", "name": "Cash"})
        with pytest.raises(DataValidationError):
            repo.update("a1", {"id": "a2"})

    def test_delete_hard_when_forced(self, repo):
        repo.insert({"id": "a1", "name": "Cash"})
        assert repo.delete("a1", force=True) is True
        assert repo.get("a1", include_deleted=True) is None
        assert repo.delete("a1", force=True) is False

    def test_delete_missing_returns_false(self, repo):
        assert repo.delete("ghost") is False


class TestSoftDelete:
    def test_soft_delete_hides_but_keeps_row(self, repo):
        repo.insert({"id": "a1", "name": "Cash"})
        assert repo.delete("a1") is True
        assert repo.get("a1") is None
        assert repo.get("a1", include_deleted=True) is not None
        assert repo.count() == 0
        assert repo.count(include_deleted=True) == 1

    def test_restore_bring_row_back(self, repo):
        repo.insert({"id": "a1", "name": "Cash"})
        repo.delete("a1")
        assert repo.restore("a1") is True
        assert repo.get("a1") is not None
        assert repo.restore("a1") is False  # already live

    def test_soft_deleted_not_in_list_or_page(self, repo):
        repo.insert({"id": "a1", "name": "Keep"})
        repo.insert({"id": "a2", "name": "Drop"})
        repo.delete("a2")
        ids = [r["id"] for r in repo.list()]
        assert ids == ["a1"]
        page = repo.page()
        assert [i["id"] for i in page.items] == ["a1"]


class TestOptimisticConcurrency:
    def test_version_increments_on_update(self, repo):
        repo.insert({"id": "a1", "name": "Cash", "version": 0})
        v1 = repo.update("a1", {"balance": "1.00"}, expected_version=0)
        assert v1["version"] == 1
        v2 = repo.update("a1", {"balance": "2.00"}, expected_version=1)
        assert v2["version"] == 2

    def test_stale_version_raises_conflict(self, repo):
        repo.insert({"id": "a1", "name": "Cash", "version": 0})
        repo.update("a1", {"balance": "1.00"}, expected_version=0)
        with pytest.raises(DataConflictError) as exc:
            repo.update("a1", {"balance": "9.99"}, expected_version=0)
        assert "version conflict" in str(exc.value)
        # row unchanged by the losing writer
        assert repo.get("a1")["balance"] == "1.00"

    def test_update_without_expected_version_still_bumps(self, repo):
        repo.insert({"id": "a1", "name": "Cash", "version": 0})
        row = repo.update("a1", {"balance": "5.00"})
        assert row["version"] == 1

    def test_update_missing_with_expected_version(self, repo):
        with pytest.raises(RowNotFound):
            repo.update("ghost", {"name": "x"}, expected_version=3)

    def test_delete_with_version_guard(self, repo):
        repo.insert({"id": "a1", "name": "Cash", "version": 0})
        assert repo.delete("a1", expected_version=5) is False
        assert repo.delete("a1", expected_version=0) is True


class TestBulk:
    def test_insert_many_atomic(self, repo):
        rows = [
            {"id": f"a{i}", "name": f"Account {i}"} for i in range(100)
        ]
        out = repo.insert_many(rows)
        assert len(out) == 100
        assert repo.count() == 100

    def test_insert_many_rolls_back_on_bad_row(self, repo):
        rows = [
            {"id": "ok1", "name": "fine"},
            {"id": "bad", "name": 123},  # wrong type -> error
            {"id": "ok2", "name": "also fine"},
        ]
        with pytest.raises(DataValidationError):
            repo.insert_many(rows)
        # atomic: nothing from the batch survived
        assert repo.count() == 0

    def test_insert_many_empty_is_noop(self, repo):
        assert repo.insert_many([]) == []

    def test_update_many_scoped_to_namespace(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        fin = Repository(eng, schema, namespace="finance")
        ops = Repository(eng, schema, namespace="ops")
        fin.insert_many(
            [{"id": "f1", "name": "F1"}, {"id": "f2", "name": "F2"}]
        )
        ops.insert({"id": "o1", "name": "O1"})
        n = fin.update_many([FilterSpec("name", FilterOp.EQ, "F1")],
                            {"balance": "42.00"})
        assert n == 1
        assert fin.get("f1")["balance"] == "42.00"
        assert ops.get("o1")["balance"] is None  # untouched
        eng.close()


class TestPaginationFilterSort:
    @pytest.fixture()
    def filled(self, repo):
        for i in range(25):
            repo.insert(
                {
                    "id": f"a{i:02d}",
                    "name": f"Account {i:02d}",
                    "balance": str(100 - i),
                    "active": 1 if i % 2 == 0 else 0,
                }
            )
        return repo

    def test_page_slices_and_totals(self, filled):
        page = filled.page(PageRequest(limit=10, offset=0))
        assert page.total == 25
        assert len(page.items) == 10
        assert page.has_more is True
        assert page.pages == 3
        page3 = filled.page(PageRequest(limit=10, offset=20))
        assert len(page3.items) == 5
        assert page3.has_more is False

    def test_invalid_page_request_rejected(self, filled):
        with pytest.raises(DataValidationError):
            PageRequest(limit=0)
        with pytest.raises(DataValidationError):
            PageRequest(offset=-1)
        with pytest.raises(DataValidationError):
            PageRequest(limit=10_001)

    def test_filters(self, filled):
        active = filled.list(
            filters=[FilterSpec("active", FilterOp.EQ, 1)]
        )
        assert len(active) == 13
        # balance is TEXT: comparison is lexicographic ("99" > "95",
        # "100" < "95") — the test documents exact stored semantics.
        hi = filled.list(
            filters=[
                FilterSpec("balance", FilterOp.GT, "95"),
                FilterSpec("active", FilterOp.EQ, 1),
            ]
        )
        assert {r["id"] for r in hi} == {"a02", "a04"}

    def test_filter_in_and_like(self, filled):
        rows = filled.list(
            filters=[FilterSpec("id", FilterOp.IN, ["a01", "a02"])]
        )
        assert {r["id"] for r in rows} == {"a01", "a02"}
        rows = filled.list(
            filters=[FilterSpec("name", FilterOp.LIKE, "Account 1%")]
        )
        assert len(rows) == 10  # a10..a19
        # empty IN matches nothing
        assert filled.list(filters=[FilterSpec("id", FilterOp.IN, [])]) == []

    def test_filter_null_checks(self, filled):
        rows = filled.list(
            filters=[FilterSpec("balance", FilterOp.NOT_NULL)]
        )
        assert len(rows) == 25
        rows = filled.list(
            filters=[FilterSpec("balance", FilterOp.IS_NULL)]
        )
        assert rows == []

    def test_filter_on_unknown_column_rejected(self, filled):
        # FilterSpec itself validates identifier shape, so craft a
        # valid-shaped but unknown column
        fs = FilterSpec("missing_col", FilterOp.EQ, 1)
        with pytest.raises(DataValidationError):
            filled.list(filters=[fs])

    def test_filter_op_whitelist(self):
        with pytest.raises(DataValidationError):
            FilterSpec("name", "regex", "x")

    def test_sorting(self, filled):
        rows = filled.list(
            sorts=[SortSpec("balance", descending=True)], limit=3
        )
        balances = [r["balance"] for r in rows]
        assert balances == sorted(balances, reverse=True)
        rows = filled.list(sorts=[SortSpec("id")], limit=5)
        assert [r["id"] for r in rows] == [
            "a00", "a01", "a02", "a03", "a04"
        ]

    def test_sort_unknown_column_rejected(self):
        with pytest.raises(DataValidationError):
            SortSpec("DROP TABLE")

    def test_count_with_filters(self, filled):
        assert filled.count() == 25
        assert filled.count(
            [FilterSpec("active", FilterOp.EQ, 0)]
        ) == 12

    def test_limit_validation(self, filled):
        with pytest.raises(DataValidationError):
            filled.list(limit=0)


class TestErrorConsistency:
    def test_unique_violation_is_typed(self, tmp_path):
        from data_utils import instruments_schema

        eng = make_engine(tmp_path)
        schema = instruments_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        repo.insert({"id": "i1", "symbol": "AAPL"})
        with pytest.raises(DataIntegrityError) as exc:
            repo.insert({"id": "i2", "symbol": "AAPL"})
        assert exc.value.code == "UNIQUE_VIOLATION"
        eng.close()

    def test_not_null_violation_is_typed(self, repo):
        repo.insert({"id": "a1", "name": "Cash"})
        # bypass prepare via direct engine use is not possible through
        # repo; instead simulate by updating to NULL a NOT NULL col
        with pytest.raises(DataValidationError):
            repo.update("a1", {"name": None})

    def test_all_errors_carry_code_and_context(self, tmp_path):
        eng = make_engine(tmp_path)
        schema = accounts_schema()
        registry_with(schema, engine=eng)
        repo = Repository(eng, schema, namespace="finance")
        with pytest.raises(DataNotFoundError) as exc:
            repo.get_or_raise("zzz")
        assert exc.value.code == "DATA_NOT_FOUND"
        assert exc.value.context["table"] == "accounts"
        eng.close()
