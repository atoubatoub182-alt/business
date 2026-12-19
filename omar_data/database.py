"""Database engine: interface + SQLite backend (real, stdlib-only).

Design notes
------------
* ``DatabaseEngine`` is the backend-neutral interface; ``SqliteEngine``
  is the working local backend (``sqlite3`` from the standard library).
* ``PostgresEngine`` is an *interface-ready stub*: it validates its
  configuration and raises :class:`~omar_data.errors.BackendUnavailableError`
  from every operation. It is NOT claimed to work — no PostgreSQL server
  exists in this environment, so no live test can back that claim.
* Connections are managed per-thread (thread-local) with an explicit
  registry so graceful shutdown can close every open connection — no
  leaks. Parameters are always bound (never interpolated) — the only
  dynamic SQL the engine ever builds is ``?``/``:name`` placeholders.
* Nested transactions use SAVEPOINTs; outermost uses BEGIN (IMMEDIATE
  for writers when requested). Busy handling: ``busy_timeout`` + a
  bounded retry loop around ``database is locked``.
* WAL mode + foreign_keys ON for file databases; integrity checks and
  health reporting are first-class.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from .errors import (
    BackendUnavailableError,
    DataBusyError,
    DataConnectionError,
    DataError,
    DataIntegrityError,
    DataTransactionError,
    DataValidationError,
)

__all__ = [
    "DatabaseEngine",
    "SqliteEngine",
    "PostgresEngine",
    "DatabaseHealth",
    "TransactionHandle",
    "connect",
]

_PARAMS = (Sequence, Mapping)


# ---------------------------------------------------------------------------
# health
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DatabaseHealth:
    """Result of a backend health probe."""

    backend: str
    healthy: bool
    detail: str = ""
    open_connections: int = 0
    path: str = ""
    checks: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "healthy": self.healthy,
            "detail": self.detail,
            "open_connections": self.open_connections,
            "path": self.path,
            "checks": dict(self.checks),
        }


# ---------------------------------------------------------------------------
# transaction handle
# ---------------------------------------------------------------------------
class TransactionHandle:
    """Explicit transaction control returned by ``begin()``.

    The context-manager form (``with engine.transaction() as tx``)
    commits on success and rolls back on any exception. Nested usage
    creates SAVEPOINTs so inner failures never poison the outer
    transaction.
    """

    def __init__(
        self, engine: "DatabaseEngine", depth: int, savepoint: str | None
    ) -> None:
        self._engine = engine
        self._depth = depth
        self._savepoint = savepoint
        self._closed = False
        self._released_as: str | None = None  # "commit" | "rollback"

    @property
    def depth(self) -> int:
        return self._depth

    @property
    def closed(self) -> bool:
        return self._closed

    def commit(self) -> None:
        if self._closed:
            raise DataTransactionError(
                "transaction already closed",
                context={"depth": self._depth},
            )
        self._engine._tx_commit(self._depth, self._savepoint)
        self._released_as = "commit"
        self._closed = True

    def rollback(self) -> None:
        if self._closed:
            raise DataTransactionError(
                "transaction already closed",
                context={"depth": self._depth},
            )
        self._engine._tx_rollback(self._depth, self._savepoint)
        self._released_as = "rollback"
        self._closed = True

    def __enter__(self) -> "TransactionHandle":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if not self._closed:
            if exc_type is None:
                self.commit()
            else:
                try:
                    self.rollback()
                except Exception:  # noqa: BLE001 - preserve original error
                    pass
        return False


# ---------------------------------------------------------------------------
# abstract engine
# ---------------------------------------------------------------------------
class DatabaseEngine(ABC):
    """Backend-neutral database interface."""

    backend_name = "abstract"

    # -- connection lifecycle --------------------------------------------
    @abstractmethod
    def execute(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> sqlite3.Cursor:
        """Run a parameterised statement; returns the cursor."""

    @abstractmethod
    def executemany(
        self, sql: str, seq: Sequence[Sequence[Any] | Mapping[str, Any]]
    ) -> sqlite3.Cursor:
        """Run a parameterised statement against many parameter sets."""

    @abstractmethod
    def query(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> list[dict[str, Any]]:
        """Fetch all rows as dicts."""

    @abstractmethod
    def query_one(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> dict[str, Any] | None:
        """Fetch the first row as a dict (or None)."""

    @abstractmethod
    def begin(self, *, immediate: bool = False) -> TransactionHandle:
        """Start a transaction (nested calls create savepoints)."""

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[TransactionHandle]:
        """Context-managed transaction: commit/rollback automatically."""
        handle = self.begin(immediate=immediate)
        try:
            yield handle
        except BaseException:
            if not handle.closed:
                try:
                    handle.rollback()
                except Exception:  # noqa: BLE001
                    pass
            raise
        else:
            if not handle.closed:
                handle.commit()

    @abstractmethod
    def close(self) -> None:
        """Close all open connections (graceful, idempotent)."""

    @abstractmethod
    def health(self) -> DatabaseHealth:
        """Probe connectivity + integrity; never raises."""

    @abstractmethod
    def integrity_check(self) -> list[str]:
        """Return a list of integrity problems (empty == OK)."""

    # -- internals used by TransactionHandle ------------------------------
    def _tx_commit(self, depth: int, savepoint: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    def _tx_rollback(self, depth: int, savepoint: str | None) -> None:  # pragma: no cover
        raise NotImplementedError

    # -- convenience ------------------------------------------------------
    def table_exists(self, table: str) -> bool:
        row = self.query_one(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        )
        return row is not None

    def __enter__(self) -> "DatabaseEngine":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# ---------------------------------------------------------------------------
# SQLite backend
# ---------------------------------------------------------------------------
class SqliteEngine(DatabaseEngine):
    """Real SQLite backend: thread-local connections, savepoints, WAL."""

    backend_name = "sqlite"

    def __init__(
        self,
        path: str | os.PathLike[str] = ":memory:",
        *,
        timeout: float = 5.0,
        busy_timeout_ms: int = 5_000,
        wal: bool = True,
        foreign_keys: bool = True,
        max_retries: int = 3,
        retry_base_delay: float = 0.02,
        create_parents: bool = True,
    ) -> None:
        self._path = str(path)
        self._is_memory = self._path in (":memory:", "") or "mode=memory" in self._path
        self._timeout = float(timeout)
        self._busy_timeout_ms = int(busy_timeout_ms)
        self._wal = bool(wal) and not self._is_memory
        self._foreign_keys = bool(foreign_keys)
        self._max_retries = max(0, int(max_retries))
        self._retry_base_delay = float(retry_base_delay)
        self._closed = False

        self._local = threading.local()
        self._registry_lock = threading.RLock()
        self._all_conns: set[sqlite3.Connection] = set()
        # per-connection transaction depth (id(conn) -> depth)
        self._tx_depth: dict[int, int] = {}
        self._savepoint_seq = 0

        if not self._is_memory and create_parents:
            try:
                Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise DataConnectionError(
                    f"cannot create database directory: {exc}",
                    context={"path": self._path},
                ) from exc
        # Fail fast if the path is unusable (wrong type, permission…).
        self._probe_open()

    # -- connection management -------------------------------------------
    def _probe_open(self) -> None:
        try:
            conn = sqlite3.connect(
                self._path, timeout=self._timeout, isolation_level=None
            )
        except (sqlite3.Error, OSError) as exc:
            raise DataConnectionError(
                f"cannot open database: {exc}",
                context={"path": self._path},
            ) from exc
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()

    def _conn(self) -> sqlite3.Connection:
        if self._closed:
            raise DataConnectionError(
                "database engine is closed",
                context={"path": self._path},
            )
        conn = getattr(self._local, "conn", None)
        if conn is None:
            try:
                conn = sqlite3.connect(
                    self._path,
                    timeout=self._timeout,
                    isolation_level=None,  # explicit transaction control
                    check_same_thread=False,
                )
            except (sqlite3.Error, OSError) as exc:
                raise DataConnectionError(
                    f"cannot open connection: {exc}",
                    context={"path": self._path},
                ) from exc
            conn.row_factory = sqlite3.Row
            self._configure(conn)
            self._local.conn = conn
            with self._registry_lock:
                self._all_conns.add(conn)
        return conn

    def _configure(self, conn: sqlite3.Connection) -> None:
        conn.execute(f"PRAGMA busy_timeout={self._busy_timeout_ms}")
        if self._foreign_keys:
            conn.execute("PRAGMA foreign_keys=ON")
        if self._wal:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.Error:
                pass  # memory/locked — defaults are safe

    @property
    def path(self) -> str:
        return self._path

    @property
    def open_connection_count(self) -> int:
        with self._registry_lock:
            return len(self._all_conns)

    # -- statement execution with bounded busy-retry ----------------------
    def _run(self, fn, *args: Any):  # noqa: ANN001
        attempt = 0
        while True:
            try:
                return fn(*args)
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                if "locked" in msg or "busy" in msg:
                    attempt += 1
                    if attempt > self._max_retries:
                        raise DataBusyError(
                            f"database busy after {attempt - 1} retries: {exc}",
                            context={"path": self._path},
                        ) from exc
                    time.sleep(self._retry_base_delay * (2 ** (attempt - 1)))
                    continue
                raise DataConnectionError(
                    f"operation failed: {exc}",
                    context={"path": self._path},
                ) from exc
            except sqlite3.IntegrityError as exc:
                msg = str(exc).lower()
                code = "DATA_INTEGRITY"
                if "unique" in msg:
                    code = "UNIQUE_VIOLATION"
                elif "foreign key" in msg:
                    code = "FOREIGN_KEY_VIOLATION"
                elif "not null" in msg:
                    code = "NOT_NULL_VIOLATION"
                raise DataIntegrityError(
                    f"constraint violation: {exc}",
                    code=code,
                    context={"path": self._path},
                ) from exc
            except sqlite3.DatabaseError as exc:
                raise DataError(
                    f"database error: {exc}",
                    code="DATA_DATABASE",
                    context={"path": self._path},
                ) from exc

    @staticmethod
    def _check_params(params: Any) -> None:
        if not isinstance(params, _PARAMS):
            raise DataValidationError(
                "query parameters must be a sequence or mapping "
                "(never interpolated into SQL)",
                context={"type": type(params).__name__},
            )
        if isinstance(params, str):
            raise DataValidationError(
                "query parameters must not be a string",
                context={},
            )

    def execute(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> sqlite3.Cursor:
        self._check_params(params)
        if not isinstance(sql, str) or not sql.strip():
            raise DataValidationError("sql must be a non-empty string")
        return self._run(self._conn().execute, sql, params)

    def executemany(
        self, sql: str, seq: Sequence[Sequence[Any] | Mapping[str, Any]]
    ) -> sqlite3.Cursor:
        if not isinstance(sql, str) or not sql.strip():
            raise DataValidationError("sql must be a non-empty string")
        return self._run(self._conn().executemany, sql, seq)

    def query(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> list[dict[str, Any]]:
        cur = self.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]

    def query_one(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> dict[str, Any] | None:
        cur = self.execute(sql, params)
        row = cur.fetchone()
        return dict(row) if row is not None else None

    # -- transactions -----------------------------------------------------
    def _depth(self) -> int:
        return self._tx_depth.get(id(self._conn()), 0)

    def begin(self, *, immediate: bool = False) -> TransactionHandle:
        conn = self._conn()
        depth = self._tx_depth.get(id(conn), 0)
        if depth == 0:
            stmt = "BEGIN IMMEDIATE" if immediate else "BEGIN"
            try:
                self._run(conn.execute, stmt)
            except DataError as exc:
                raise DataTransactionError(
                    f"cannot begin transaction: {exc}",
                    context={"path": self._path},
                ) from exc
            self._tx_depth[id(conn)] = 1
            return TransactionHandle(self, 1, None)
        # nested -> savepoint
        self._savepoint_seq += 1
        name = f"sp_{depth}_{self._savepoint_seq}"
        try:
            self._run(conn.execute, f"SAVEPOINT {name}")
        except DataError as exc:
            raise DataTransactionError(
                f"cannot create savepoint: {exc}",
                context={"path": self._path, "depth": depth},
            ) from exc
        self._tx_depth[id(conn)] = depth + 1
        return TransactionHandle(self, depth + 1, name)

    def _tx_commit(self, depth: int, savepoint: str | None) -> None:
        conn = self._conn()
        current = self._tx_depth.get(id(conn), 0)
        if current != depth:
            raise DataTransactionError(
                "transaction depth mismatch (out-of-order close?)",
                context={"expected": depth, "actual": current},
            )
        try:
            if savepoint is None:
                self._run(conn.execute, "COMMIT")
            else:
                self._run(conn.execute, f"RELEASE SAVEPOINT {savepoint}")
        except DataError as exc:
            # A failed COMMIT must not leave a dangling open transaction.
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            self._tx_depth[id(conn)] = 0
            raise DataTransactionError(
                f"commit failed: {exc}",
                context={"path": self._path, "depth": depth},
            ) from exc
        self._tx_depth[id(conn)] = depth - 1

    def _tx_rollback(self, depth: int, savepoint: str | None) -> None:
        conn = self._conn()
        current = self._tx_depth.get(id(conn), 0)
        if current != depth:
            raise DataTransactionError(
                "transaction depth mismatch (out-of-order close?)",
                context={"expected": depth, "actual": current},
            )
        try:
            if savepoint is None:
                conn.execute("ROLLBACK")
            else:
                conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        except sqlite3.Error as exc:
            raise DataTransactionError(
                f"rollback failed: {exc}",
                context={"path": self._path, "depth": depth},
            ) from exc
        self._tx_depth[id(conn)] = depth - 1

    # -- integrity & health ----------------------------------------------
    def integrity_check(self) -> list[str]:
        try:
            rows = self.query("PRAGMA integrity_check")
        except DataError as exc:
            return [f"integrity check failed to run: {exc}"]
        problems = [
            str(list(r.values())[0]) for r in rows if list(r.values())[0] != "ok"
        ]
        return problems

    def backup_to(self, dest_path: str | os.PathLike[str]) -> None:
        """Online consistent backup of THIS engine to ``dest_path``.

        Uses SQLite's backup API on the live connection, so it works
        for file databases AND ``:memory:`` engines alike.
        """
        if self._closed:
            raise DataConnectionError(
                "cannot back up a closed engine",
                context={"path": self._path},
            )
        src = self._conn()
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
            try:
                dst.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass  # destination is not WAL — nothing to checkpoint
        except sqlite3.Error as exc:
            raise DataError(
                f"backup failed: {exc}",
                code="DATA_BACKUP_FAILED",
                context={"path": self._path},
            ) from exc
        finally:
            dst.close()

    def health(self) -> DatabaseHealth:
        if self._closed:
            return DatabaseHealth(
                backend=self.backend_name,
                healthy=False,
                detail="engine closed",
                path=self._path,
            )
        try:
            self.execute("SELECT 1")
            problems = self.integrity_check()
            fk_rows = self.query("PRAGMA foreign_keys")
            fk_on = bool(fk_rows and list(fk_rows[0].values())[0])
            mode_rows = self.query("PRAGMA journal_mode")
            mode = (
                str(list(mode_rows[0].values())[0]).lower()
                if mode_rows
                else "?"
            )
        except DataError as exc:
            return DatabaseHealth(
                backend=self.backend_name,
                healthy=False,
                detail=str(exc),
                path=self._path,
                open_connections=self.open_connection_count,
            )
        healthy = not problems
        return DatabaseHealth(
            backend=self.backend_name,
            healthy=healthy,
            detail="ok" if healthy else "; ".join(problems[:3]),
            open_connections=self.open_connection_count,
            path=self._path,
            checks={
                "integrity": "ok" if healthy else problems[:5],
                "foreign_keys": fk_on,
                "journal_mode": mode,
                "wal_enabled": mode == "wal",
            },
        )

    # -- lifecycle --------------------------------------------------------
    def close(self) -> None:
        """Roll back open transactions, checkpoint WAL, close everything."""
        with self._registry_lock:
            conns = list(self._all_conns)
            self._all_conns.clear()
        self._closed = True
        for conn in conns:
            try:
                if self._wal:
                    try:
                        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    except sqlite3.Error:
                        pass
                conn.close()
            except sqlite3.Error:
                pass  # already closed / busy — best effort
            finally:
                self._tx_depth.pop(id(conn), None)
        self._local = threading.local()

    def reopen(self) -> None:
        """Re-open after close (same path; data persists on disk)."""
        if not self._closed:
            return
        self._closed = False
        self._probe_open()


def connect(path: str | os.PathLike[str] = ":memory:", **kwargs: Any) -> SqliteEngine:
    """Factory: create a :class:`SqliteEngine` (the working backend)."""
    return SqliteEngine(path, **kwargs)


# ---------------------------------------------------------------------------
# PostgreSQL — interface-ready, NOT implemented here
# ---------------------------------------------------------------------------
class PostgresEngine(DatabaseEngine):
    """PostgreSQL adapter — interface only, deliberately unusable.

    No PostgreSQL server, driver (``psycopg``), or network endpoint is
    available in this environment, so this class **never pretends to
    work**: construction validates configuration, and every operation
    raises :class:`~omar_data.errors.BackendUnavailableError` with a
    message that says exactly that. When a real driver + server exist,
    subclass and override the operation methods.
    """

    backend_name = "postgres"

    def __init__(
        self,
        dsn: str,
        *,
        min_connections: int = 1,
        max_connections: int = 10,
    ) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise DataValidationError(
                "postgres DSN must be a non-empty string"
            )
        if min_connections < 1 or max_connections < min_connections:
            raise DataValidationError(
                "invalid connection pool bounds",
                context={"min": min_connections, "max": max_connections},
            )
        self._dsn = dsn
        self._min = min_connections
        self._max = max_connections
        self._closed = False

    def _unavailable(self, op: str) -> BackendUnavailableError:
        return BackendUnavailableError(
            f"PostgreSQL backend cannot {op}: no driver or server is "
            "available in this environment (interface prepared only — "
            "NOT implemented)",
            context={"op": op, "backend": "postgres"},
        )

    # -- interface (all raise by design) ----------------------------------
    def execute(self, sql, params=()):  # type: ignore[override]
        raise self._unavailable("execute")

    def executemany(self, sql, seq):  # type: ignore[override]
        raise self._unavailable("executemany")

    def query(self, sql, params=()):  # type: ignore[override]
        raise self._unavailable("query")

    def query_one(self, sql, params=()):  # type: ignore[override]
        raise self._unavailable("query_one")

    def begin(self, *, immediate: bool = False) -> TransactionHandle:  # type: ignore[override]
        raise self._unavailable("begin a transaction")

    def close(self) -> None:
        self._closed = True

    def health(self) -> DatabaseHealth:
        return DatabaseHealth(
            backend="postgres",
            healthy=False,
            detail=(
                "not implemented — no PostgreSQL driver/server available "
                "(interface prepared only)"
            ),
            path="",
            checks={"implemented": False},
        )

    def integrity_check(self) -> list[str]:
        return [
            "postgres backend not implemented "
            "(no driver/server available in this environment)"
        ]
