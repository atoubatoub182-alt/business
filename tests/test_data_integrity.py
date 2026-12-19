"""Group 19: Data integrity & quality — validation, quarantine,
Money/currency, event time, missing data, quality reports."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from data_utils import accounts_schema, memory_engine
from omar_data import (
    MISSING,
    DataValidationError,
    Money,
    QuarantineStore,
    RecordValidator,
    SourceInfo,
    ValidationIssue,
    quality_report,
    validate_currency,
    validate_event_time,
)
from omar_data.types import ColumnDef, TableSchema


class TestMoney:
    def test_from_string_exact(self):
        m = Money("12.34", "USD")
        assert m.amount == Decimal("12.34")
        assert m.currency == "USD"
        assert m.scale == 2

    def test_from_int(self):
        m = Money(5, "EUR")
        assert m.amount == Decimal("5.00")

    def test_from_decimal(self):
        m = Money(Decimal("0.10"), "TND", scale=3)
        assert m.amount == Decimal("0.100")

    def test_float_rejected_explicitly(self):
        with pytest.raises(DataValidationError) as exc:
            Money(12.34)
        assert "float" in str(exc.value)

    def test_invalid_string_rejected(self):
        with pytest.raises(DataValidationError):
            Money("not-a-number")

    def test_invalid_currency_rejected(self):
        with pytest.raises(DataValidationError):
            Money("1.00", "usd")
        with pytest.raises(DataValidationError):
            Money("1.00", "DOLLARS")

    def test_arithmetic_same_currency(self):
        a = Money("10.00")
        b = Money("2.50")
        assert (a + b).amount == Decimal("12.50")
        assert (a - b).amount == Decimal("7.50")
        assert (a * 3).amount == Decimal("30.00")
        assert (-a).amount == Decimal("-10.00")
        assert abs(Money("-3.00")).amount == Decimal("3.00")

    def test_currency_mismatch_rejected(self):
        with pytest.raises(DataValidationError):
            Money("1.00", "USD") + Money("1.00", "EUR")

    def test_multiply_by_float_rejected(self):
        with pytest.raises(DataValidationError):
            Money("10.00") * 1.5

    def test_equality_and_hash(self):
        assert Money("1.00") == Money("1.00")
        assert Money("1.00") != Money("1.01")
        assert Money("1.00", "USD") != Money("1.00", "EUR")
        assert hash(Money("1.00")) == hash(Money("1.00"))

    def test_comparison(self):
        assert Money("1.00") < Money("2.00")
        assert Money("2.00") <= Money("2.00")
        assert Money("1.00") > Money("0.99")

    def test_quantize_and_zero(self):
        m = Money("1.005", scale=3)
        q = m.quantize(2)
        assert q.scale == 2
        z = Money.zero("JPY", scale=0)
        assert z.amount == Decimal(0)
        assert z.scale == 0

    def test_as_dict_and_repr(self):
        m = Money("12.34", "USD")
        assert m.as_dict() == {
            "amount": "12.34", "currency": "USD", "scale": 2
        }
        assert "USD" in repr(m)
        assert "USD" in str(m)

    def test_scale_bounds(self):
        with pytest.raises(DataValidationError):
            Money("1.00", scale=-1)
        with pytest.raises(DataValidationError):
            Money("1.00", scale=11)

    def test_no_silent_coercion_of_unsupported_type(self):
        with pytest.raises(DataValidationError):
            Money(None)  # type: ignore[arg-type]


class TestCurrencyAndEventTime:
    def test_validate_currency_ok(self):
        assert validate_currency("USD") == "USD"
        assert validate_currency("TND") == "TND"

    def test_validate_currency_bad(self):
        for bad in ("usd", "US", "USDD", "", None, 42):
            with pytest.raises(DataValidationError):
                validate_currency(bad)  # type: ignore[arg-type]

    def test_event_time_accepts_aware(self):
        out = validate_event_time("2026-12-18T10:00:00+01:00")
        assert out == "2026-12-18T09:00:00+00:00"  # normalised to UTC

    def test_event_time_accepts_datetime(self):
        dt = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
        assert validate_event_time(dt).startswith("2026-06-01")

    def test_event_time_rejects_naive(self):
        with pytest.raises(DataValidationError):
            validate_event_time("2026-12-18T10:00:00")

    def test_event_time_rejects_garbage(self):
        with pytest.raises(DataValidationError):
            validate_event_time("not-a-date")
        with pytest.raises(DataValidationError):
            validate_event_time(12345)


class TestSourceInfo:
    def test_valid_source(self):
        s = SourceInfo("vendor-a", reliability=0.9,
                       collected_at="2026-12-18T10:00:00+00:00")
        assert s.reliability == 0.9
        assert s.as_dict()["source_id"] == "vendor-a"

    def test_reliability_bounds(self):
        with pytest.raises(DataValidationError):
            SourceInfo("v", reliability=1.5)
        with pytest.raises(DataValidationError):
            SourceInfo("v", reliability=-0.1)

    def test_source_id_required(self):
        with pytest.raises(DataValidationError):
            SourceInfo("")

    def test_collected_at_must_be_aware(self):
        with pytest.raises(DataValidationError):
            SourceInfo("v", collected_at="2026-12-18T10:00:00")


class TestRecordValidator:
    def _validator(self) -> RecordValidator:
        schema = TableSchema(
            name="trades",
            columns=(
                ColumnDef("id", "TEXT", primary_key=True),
                ColumnDef("namespace", "TEXT", nullable=False),
                ColumnDef("symbol", "TEXT", nullable=False),
                ColumnDef("amount", "TEXT"),
                ColumnDef("currency", "TEXT"),
                ColumnDef("occurred_at", "TEXT"),
                ColumnDef("note", "TEXT"),
            ),
        )
        return RecordValidator(
            schema,
            money_columns={"amount": "currency"},
            event_time_columns=("occurred_at",),
            required_extra=("symbol",),
        )

    def test_valid_record(self):
        v = self._validator()
        res = v.validate(
            {
                "id": "t1", "namespace": "finance", "symbol": "AAPL",
                "amount": "12.34", "currency": "USD",
                "occurred_at": "2026-12-18T10:00:00+00:00",
            }
        )
        assert res.ok
        assert res.record["amount"] == "12.34"
        assert res.record["occurred_at"] == "2026-12-18T10:00:00+00:00"

    def test_missing_required_field(self):
        v = self._validator()
        res = v.validate({"id": "t1", "namespace": "finance"})
        assert not res.ok
        assert "symbol" in res.missing_fields

    def test_type_error_reported(self):
        v = self._validator()
        res = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": 123}
        )
        assert not res.ok

    def test_unknown_column_reported(self):
        v = self._validator()
        res = v.validate(
            {"id": "t1", "namespace": "finance", "bogus": 1}
        )
        assert not res.ok

    def test_bad_event_time_reported(self):
        v = self._validator()
        res = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": "AAPL",
             "occurred_at": "yesterday"}
        )
        assert not res.ok
        assert any(i.code == "EVENT_TIME" for i in res.issues)

    def test_naive_event_time_reported(self):
        v = self._validator()
        res = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": "AAPL",
             "occurred_at": "2026-12-18T10:00:00"}
        )
        assert not res.ok

    def test_bad_currency_reported(self):
        v = self._validator()
        res = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": "AAPL",
             "amount": "1.00", "currency": "usd"}
        )
        assert not res.ok
        assert any(i.code == "MONEY" for i in res.issues)

    def test_float_amount_rejected(self):
        v = self._validator()
        res = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": "AAPL",
             "amount": 12.34}  # float never allowed for money
        )
        assert not res.ok

    def test_missing_sentinel_becomes_missing_field(self):
        v = self._validator()
        res = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": "AAPL",
             "note": MISSING}
        )
        assert res.ok  # missing data is a WARNING, not an error
        assert "note" in res.missing_fields
        assert res.record["note"] is None
        assert any(w.code == "MISSING" for w in res.warnings)

    def test_null_vs_missing_are_distinct(self):
        v = self._validator()
        res_null = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": "AAPL",
             "note": None}
        )
        res_missing = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": "AAPL",
             "note": MISSING}
        )
        # both ok, but only MISSING is reported as a missing indicator
        assert res_null.ok and res_missing.ok
        assert res_null.missing_fields == []
        assert res_missing.missing_fields == ["note"]

    def test_raise_for_issues(self):
        v = self._validator()
        res = v.validate({"id": "t1"})
        with pytest.raises(DataValidationError):
            res.raise_for_issues()
        ok = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": "AAPL"}
        )
        assert ok.raise_for_issues() is ok

    def test_validation_result_as_dict(self):
        v = self._validator()
        res = v.validate({"id": "t1"})
        d = res.as_dict()
        assert d["ok"] is False
        assert d["issues"]
        assert "symbol" in d["missing_fields"]

    def test_money_column_normalises_currency(self):
        v = self._validator()
        res = v.validate(
            {"id": "t1", "namespace": "finance", "symbol": "AAPL",
             "amount": "99.99", "currency": "USD"}
        )
        assert res.ok
        assert res.record["currency"] == "USD"

    def test_partial_validation_skips_structural(self):
        v = self._validator()
        res = v.validate({"note": "hello"}, partial=True)
        assert res.ok


class TestQuarantine:
    def test_quarantine_invalid_record(self):
        eng = memory_engine()
        q = QuarantineStore(eng)
        issues = [
            ValidationIssue("symbol", "REQUIRED", "missing"),
            ValidationIssue("amount", "MONEY", "float not allowed"),
        ]
        qid = q.quarantine(
            "trades", {"id": "bad", "amount": 12.34}, issues,
            namespace="finance",
        )
        assert qid >= 1
        assert q.count() == 1
        entries = q.entries(namespace="finance")
        assert entries[0]["table"] == "trades"
        assert len(entries[0]["issues"]) == 2
        eng.close()

    def test_quarantine_namespace_isolation(self):
        eng = memory_engine()
        q = QuarantineStore(eng)
        q.quarantine("t", {}, [ValidationIssue("x", "E", "m")],
                     namespace="finance")
        q.quarantine("t", {}, [ValidationIssue("x", "E", "m")],
                     namespace="ops")
        assert len(q.entries(namespace="finance")) == 1
        assert len(q.entries(namespace="ops")) == 1
        eng.close()

    def test_in_memory_quarantine_without_engine(self):
        q = QuarantineStore()
        q.quarantine("t", {"a": 1},
                     [ValidationIssue("a", "E", "m")],
                     namespace="finance")
        assert q.count() == 1
        assert q.clear() == 1
        assert q.count() == 0

    def test_invalid_records_never_mix_with_valid_data(self):
        """The pipeline: validate -> valid rows to repo, invalid to
        quarantine — never the same table."""
        eng = memory_engine()
        from omar_data import ColumnDef, Repository, SchemaRegistry

        schema = TableSchema(
            name="trades",
            columns=(
                ColumnDef("id", "TEXT", primary_key=True),
                ColumnDef("namespace", "TEXT", nullable=False),
                ColumnDef("symbol", "TEXT", nullable=False),
            ),
        )
        reg = SchemaRegistry(eng)
        reg.register(schema)
        reg.apply()
        repo = Repository(eng, schema, namespace="finance")
        validator = RecordValidator(schema)
        q = QuarantineStore(eng)

        batch = [
            {"id": "t1", "namespace": "finance", "symbol": "AAPL"},
            {"id": "t2", "namespace": "finance"},  # missing symbol
            {"id": "t3", "namespace": "finance", "symbol": "MSFT"},
        ]
        for row in batch:
            res = validator.validate(row)
            if res.ok:
                repo.insert(res.record)
            else:
                q.quarantine("trades", row, res.issues,
                             namespace="finance")
        assert repo.count() == 2
        assert q.count() == 1
        # quarantined row is NOT retrievable from the data table
        assert repo.get("t2") is None
        eng.close()


class TestQualityReport:
    def _rows(self):
        return [
            {"id": "a", "namespace": "f", "name": "A",
             "balance": "1.00", "active": 1, "version": 0,
             "deleted_at": None},
            {"id": "b", "namespace": "f", "name": "B",
             "balance": None, "active": 0, "version": 0,
             "deleted_at": None},
            {"id": "a", "namespace": "f", "name": "A-dup",
             "balance": None, "active": 1, "version": 0,
             "deleted_at": None},
        ]

    def test_counts_and_duplicates(self):
        rep = quality_report(self._rows(), accounts_schema(),
                             key_columns=("id",))
        assert rep["total"] == 3
        assert rep["duplicates"] == 1
        assert rep["unique_keys"] == 2

    def test_null_rates(self):
        rep = quality_report(self._rows(), accounts_schema())
        # report rounds rates to 4 decimals
        assert rep["null_rates"]["balance"] == 0.6667
        assert rep["null_rates"]["name"] == 0.0

    def test_empty_batch(self):
        rep = quality_report([], accounts_schema())
        assert rep["total"] == 0
        assert rep["duplicates"] == 0
        assert all(v == 0.0 for v in rep["null_rates"].values())

    def test_report_columns_match_schema(self):
        rep = quality_report(self._rows(), accounts_schema())
        assert set(rep["columns"]) == set(accounts_schema().column_names)
