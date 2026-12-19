"""Group 6: Schema validation, DDL, drift detection, compatibility."""

from __future__ import annotations

import pytest

from data_utils import accounts_schema, make_engine, memory_engine
from omar_data import (
    ColumnDef,
    DataValidationError,
    DDL,
    IndexDef,
    SchemaError,
    SchemaRegistry,
    TableSchema,
    validate_row,
)


class TestSchemaDefinition:
    def test_valid_schema_shape(self):
        s = accounts_schema()
        assert s.name == "accounts"
        assert s.primary_key == "id"
        assert s.namespace_column == "namespace"
        assert s.version_column == "version"
        assert s.soft_delete_column == "deleted_at"
        assert "name" in s.column_names

    def test_requires_exactly_one_pk(self):
        with pytest.raises(DataValidationError):
            TableSchema(
                name="t",
                columns=(ColumnDef("a", "TEXT"), ColumnDef("b", "TEXT")),
            )
        with pytest.raises(DataValidationError):
            TableSchema(
                name="t",
                columns=(
                    ColumnDef("a", "TEXT", primary_key=True),
                    ColumnDef("b", "TEXT", primary_key=True),
                ),
            )

    def test_requires_columns(self):
        with pytest.raises(DataValidationError):
            TableSchema(name="t", columns=())

    def test_duplicate_columns_rejected(self):
        with pytest.raises(DataValidationError):
            TableSchema(
                name="t",
                columns=(
                    ColumnDef("a", "TEXT", primary_key=True),
                    ColumnDef("a", "TEXT"),
                ),
            )

    def test_bad_sql_type_rejected(self):
        with pytest.raises(DataValidationError):
            ColumnDef("a", "VARCHAR(255)")
        with pytest.raises(DataValidationError):
            ColumnDef("a", "text; DROP TABLE x")

    def test_identifier_shape_enforced(self):
        with pytest.raises(DataValidationError):
            ColumnDef("BadName", "TEXT")
        with pytest.raises(DataValidationError):
            TableSchema(
                name="BadTable",
                columns=(ColumnDef("id", "TEXT", primary_key=True),),
            )
        with pytest.raises(DataValidationError):
            ColumnDef("a; DROP TABLE t", "TEXT")

    def test_special_column_must_exist(self):
        with pytest.raises(DataValidationError):
            TableSchema(
                name="t",
                columns=(ColumnDef("id", "TEXT", primary_key=True),),
                namespace_column="namespace",
            )

    def test_version_column_must_be_integer_at_repo_level(self):
        from omar_data import Repository

        eng = memory_engine()
        s = TableSchema(
            name="t",
            columns=(
                ColumnDef("id", "TEXT", primary_key=True),
                ColumnDef("namespace", "TEXT"),
                ColumnDef("ver", "TEXT"),
            ),
            version_column="ver",
        )
        with pytest.raises(DataValidationError):
            Repository(eng, s, namespace="ns")
        eng.close()

    def test_fk_reference_identifier_validated(self):
        with pytest.raises(DataValidationError):
            ColumnDef("p", "TEXT", references=("Bad Table", "id"))

    def test_from_dict_roundtrip(self):
        spec = {
            "name": "things",
            "columns": [
                {"name": "id", "sql_type": "TEXT", "primary_key": True},
                {"name": "namespace", "sql_type": "TEXT"},
                {"name": "n", "sql_type": "INTEGER", "default": 3},
            ],
            "indexes": [{"columns": ["n"], "unique": False}],
        }
        s = TableSchema.from_dict(spec)
        assert s.primary_key == "id"
        assert s.column("n").default == 3
        assert s.indexes[0].columns == ("n",)


class TestRowValidation:
    def test_valid_row(self):
        row = validate_row(
            accounts_schema(),
            {"id": "a1", "namespace": "finance", "name": "Cash",
             "balance": "1.00"},
        )
        assert row["id"] == "a1"

    def test_missing_required(self):
        with pytest.raises(DataValidationError):
            validate_row(accounts_schema(), {"id": "a1"})

    def test_unknown_column(self):
        with pytest.raises(DataValidationError):
            validate_row(accounts_schema(), {"id": "a", "nope": 1})

    def test_type_mismatch(self):
        with pytest.raises(DataValidationError):
            validate_row(accounts_schema(), {"id": "a", "name": "n",
                                             "active": "yes"})

    def test_default_applied(self):
        row = validate_row(
            accounts_schema(),
            {"id": "a", "namespace": "finance", "name": "n"},
        )
        assert row["version"] == 0  # column default

    def test_null_not_allowed(self):
        with pytest.raises(DataValidationError):
            validate_row(accounts_schema(), {"id": "a", "name": None})


class TestDDL:
    def test_create_table_statement_shape(self):
        stmt = DDL.create_table(accounts_schema())
        assert "CREATE TABLE IF NOT EXISTS \"accounts\"" in stmt
        # namespace-isolated tables use a composite primary key so the
        # same logical id may exist in different namespaces
        assert '"id" TEXT NOT NULL' in stmt
        assert 'PRIMARY KEY ("namespace", "id")' in stmt
        assert '"name" TEXT NOT NULL' in stmt
        assert "CREATE" in stmt

    def test_create_table_without_namespace_is_single_pk(self):
        """A schema without a namespace column keeps the classic
        single-column primary key."""
        schema = TableSchema(
            name="solo",
            columns=(
                ColumnDef("id", "TEXT", primary_key=True, nullable=False),
                ColumnDef("v", "INTEGER", nullable=False),
            ),
            namespace_column=None,
        )
        stmt = DDL.create_table(schema)
        assert '"id" TEXT PRIMARY KEY' in stmt
        assert "PRIMARY KEY (" not in stmt

    def test_create_index(self):
        stmt = DDL.create_index("accounts", ("name",), name="ix_name")
        assert 'CREATE INDEX IF NOT EXISTS "ix_name"' in stmt
        assert 'ON "accounts" ("name")' in stmt

    def test_ddl_identifier_injection_rejected(self):
        with pytest.raises(DataValidationError):
            DDL.drop_table('t"; DROP TABLE accounts; --')

    def test_if_not_exists_is_idempotent(self, tmp_path):
        eng = make_engine(tmp_path)
        stmt = DDL.create_table(accounts_schema())
        eng.execute(stmt)
        eng.execute(stmt)  # second run must not raise
        assert eng.table_exists("accounts")
        eng.close()


class TestRegistryAndDrift:
    def test_register_and_apply_introspect(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        reg.register(accounts_schema())
        assert "accounts" in reg
        assert reg.tables == ("accounts",)
        reg.apply()
        assert "accounts" in reg.live_tables()
        cols = reg.live_columns("accounts")
        assert cols["id"] == "TEXT"
        assert cols["version"] == "INTEGER"
        eng.close()

    def test_duplicate_registration_rejected(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        reg.register(accounts_schema())
        with pytest.raises(SchemaError):
            reg.register(accounts_schema())
        reg.register(accounts_schema(), replace=True)  # explicit ok
        eng.close()

    def test_unknown_table_lookup(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        with pytest.raises(SchemaError):
            reg.get("ghost")
        eng.close()

    def test_no_drift_when_applied(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        reg.register(accounts_schema())
        reg.apply()
        report = reg.detect_drift()
        assert report.has_drift is False
        reg.startup_check()  # does not raise
        eng.close()

    def test_missing_table_drift_detected(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        reg.register(accounts_schema())  # never applied
        report = reg.detect_drift()
        assert report.has_drift
        assert report.missing_tables == ["accounts"]
        with pytest.raises(SchemaError) as exc:
            reg.startup_check()
        assert exc.value.code == "SCHEMA_INCOMPATIBLE"
        eng.close()

    def test_missing_column_drift_detected(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        reg.register(accounts_schema())
        reg.apply()
        eng.execute('ALTER TABLE accounts DROP COLUMN balance')
        report = reg.detect_drift(ignore_extra_tables=True)
        assert report.missing_columns["accounts"] == ["balance"]
        with pytest.raises(SchemaError):
            reg.startup_check()
        eng.close()

    def test_type_mismatch_drift(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        reg.register(accounts_schema())
        reg.apply()
        # recreate balance with the wrong type
        eng.execute('ALTER TABLE accounts DROP COLUMN balance')
        eng.execute('ALTER TABLE accounts ADD COLUMN balance INTEGER')
        report = reg.detect_drift(ignore_extra_tables=True)
        assert any(
            m["column"] == "balance" for m in report.type_mismatches
        )
        eng.close()

    def test_extra_table_reported_but_tolerated_at_startup(
        self, tmp_path
    ):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        reg.register(accounts_schema())
        reg.apply()
        eng.execute("CREATE TABLE other_module (id TEXT PRIMARY KEY)")
        report = reg.detect_drift()
        assert report.extra_tables == ["other_module"]
        # startup tolerates additive drift (other modules own tables)
        reg.startup_check()
        eng.close()

    def test_drift_report_as_dict_and_raise(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        reg.register(accounts_schema())
        report = reg.detect_drift()
        d = report.as_dict()
        assert d["has_drift"] is True
        with pytest.raises(SchemaError) as exc:
            report.raise_if_drift()
        assert exc.value.code == "SCHEMA_DRIFT"
        eng.close()

    def test_schema_snapshot_json(self, tmp_path):
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng)
        reg.register(accounts_schema())
        snap = reg.snapshot()
        assert "accounts" in snap
        assert snap["accounts"]["version_column"] == "version"
        import json

        json.loads(reg.snapshot_json())  # must be valid JSON
        eng.close()

    def test_future_module_registers_own_schema_without_core_change(
        self, tmp_path
    ):
        """Extension point: new tables arrive via registry only."""
        eng = make_engine(tmp_path)
        reg = SchemaRegistry(eng, owner="data.infrastructure")
        future = TableSchema(
            name="risk_scenarios",
            columns=(
                ColumnDef("id", "TEXT", primary_key=True),
                ColumnDef("namespace", "TEXT"),
                ColumnDef("payload", "TEXT"),
            ),
            indexes=(IndexDef(("payload",)),),
        )
        reg.register(future)
        reg.apply()
        assert "risk_scenarios" in reg.live_tables()
        eng.close()
