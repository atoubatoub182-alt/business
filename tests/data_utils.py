"""Shared helpers for the Phase 1.3 data-infrastructure test suite.

Everything here is offline: local SQLite files under tmp dirs, local
filesystem storage, in-process caches. Test success never depends on
internet access or external services.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from omar_core import CoreEngine  # noqa: E402
from omar_data import (  # noqa: E402
    ColumnDef,
    DataInfrastructureModule,
    IndexDef,
    ResourceLimits,
    SchemaRegistry,
    SqliteEngine,
    TableSchema,
)


def make_engine(tmp_path: Path, *, name: str = "db.sqlite3") -> SqliteEngine:
    """A file-backed SQLite engine under the test's tmp dir (WAL on)."""
    return SqliteEngine(str(tmp_path / name), busy_timeout_ms=2_000)


def memory_engine() -> SqliteEngine:
    return SqliteEngine(":memory:")


def accounts_schema() -> TableSchema:
    """A representative table exercising all special columns."""
    return TableSchema(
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


def instruments_schema() -> TableSchema:
    return TableSchema(
        name="instruments",
        columns=(
            ColumnDef("id", "TEXT", primary_key=True),
            ColumnDef("namespace", "TEXT", nullable=False),
            ColumnDef("symbol", "TEXT", nullable=False, unique=True),
            ColumnDef("currency", "TEXT"),
            ColumnDef("price", "TEXT"),
            ColumnDef("version", "INTEGER", nullable=False, default=0),
            ColumnDef("deleted_at", "INTEGER"),
        ),
        indexes=(IndexDef(("symbol",), unique=True),),
        soft_delete_column="deleted_at",
        version_column="version",
    )


def registry_with(*schemas: TableSchema, engine: SqliteEngine) -> SchemaRegistry:
    reg = SchemaRegistry(engine)
    for s in schemas:
        reg.register(s)
    reg.apply()
    return reg


DEFAULT_DATA_MODULE_CFG: dict[str, Any] = {}


def make_data_engine(
    tmp_path: Path,
    module_cfg: Mapping[str, Any] | None = None,
    *,
    register: list[Any] | None = None,
    start: bool = True,
    db_name: str = "core-db.sqlite3",
) -> tuple[CoreEngine, DataInfrastructureModule]:
    """Build an engine with the data module (and optional extras)."""
    cfg: dict[str, Any] = {
        "modules": {
            "data.infrastructure": {
                "database": {"path": str(tmp_path / db_name)},
                "storage": {"root": str(tmp_path / "storage")},
                "backup": {"dir": str(tmp_path / "backups")},
                **dict(module_cfg or {}),
            }
        }
    }
    engine = CoreEngine(cfg)
    mod = DataInfrastructureModule()
    engine.register_module(mod)
    for extra in register or []:
        engine.register_module(extra)
    if start:
        engine.start()
    return engine, mod


def make_ai_and_data_engine(
    tmp_path: Path,
    *,
    start: bool = True,
) -> tuple[CoreEngine, Any, DataInfrastructureModule]:
    """Engine hosting BOTH Phase 1.2 AI and Phase 1.3 data modules."""
    from omar_ai import AIIntelligenceModule

    cfg = {
        "modules": {
            "ai.intelligence": {
                "providers": [
                    {"id": "mock", "kind": "mock",
                     "models": ["mock-standard"]}
                ],
                "retry": {"max_attempts": 2, "base_delay": 0.0,
                          "max_delay": 0.0, "jitter": 0.0},
            },
            "data.infrastructure": {
                "database": {"path": str(tmp_path / "both.sqlite3")},
                "storage": {"root": str(tmp_path / "storage")},
                "backup": {"dir": str(tmp_path / "backups")},
            },
        }
    }
    engine = CoreEngine(cfg)
    ai_mod = AIIntelligenceModule()
    data_mod = DataInfrastructureModule()
    engine.register_module(ai_mod)
    engine.register_module(data_mod)
    if start:
        engine.start()
    return engine, ai_mod, data_mod


__all__ = [
    "make_engine",
    "memory_engine",
    "accounts_schema",
    "instruments_schema",
    "registry_with",
    "make_data_engine",
    "make_ai_and_data_engine",
    "DEFAULT_DATA_MODULE_CFG",
    "ResourceLimits",
]
