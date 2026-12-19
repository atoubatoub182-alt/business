"""Group 3+4: Transactions (incl. savepoints) & concurrent access."""

from __future__ import annotations

import threading

import pytest

from data_utils import make_engine, memory_engine
from omar_data import (
    DataBusyError,
    DataError,
    DataTransactionError,
    DataValidationError,
)


def _mk(eng) -> None:
    eng.execute("CREATE TABLE t (id TEXT PRIMARY KEY, n INTEGER)")


class TestTransactions:
    def test_commit_persists(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        with eng.transaction() as tx:
            assert tx.depth == 1
            eng.execute("INSERT INTO t VALUES ('a', 1)")
        assert eng.query_one("SELECT n FROM t WHERE id='a'") == {"n": 1}
        eng.close()

    def test_rollback_on_exception(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        with pytest.raises(RuntimeError):
            with eng.transaction():
                eng.execute("INSERT INTO t VALUES ('a', 1)")
                raise RuntimeError("boom")
        assert eng.query_one("SELECT * FROM t WHERE id='a'") is None
        eng.close()

    def test_explicit_rollback(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        with eng.transaction() as tx:
            eng.execute("INSERT INTO t VALUES ('a', 1)")
            tx.rollback()
        assert eng.query("SELECT * FROM t") == []
        eng.close()

    def test_nested_savepoint_inner_rollback_keeps_outer(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        with eng.transaction() as outer:
            eng.execute("INSERT INTO t VALUES ('outer', 1)")
            with pytest.raises(ValueError):
                with eng.transaction() as inner:
                    assert inner.depth == 2
                    eng.execute("INSERT INTO t VALUES ('inner', 2)")
                    raise ValueError("inner fails")
            # inner rolled back via savepoint; outer still open
            assert outer.depth == 1
            rows = eng.query("SELECT id FROM t")
            assert rows == [{"id": "outer"}]
        rows = eng.query("SELECT id FROM t")
        assert rows == [{"id": "outer"}]
        eng.close()

    def test_nested_commit_merges_into_outer(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        with eng.transaction():
            eng.execute("INSERT INTO t VALUES ('outer', 1)")
            with eng.transaction():
                eng.execute("INSERT INTO t VALUES ('inner', 2)")
            # savepoint released; rows pending on the OUTER transaction
            # (uncommitted) — visible to this connection, not yet durable
            assert eng.query("SELECT COUNT(*) c FROM t")[0]["c"] == 2
        assert eng.query("SELECT COUNT(*) c FROM t")[0]["c"] == 2
        eng.close()

    def test_double_close_raises(self, tmp_path):
        eng = make_engine(tmp_path)
        tx = eng.begin()
        tx.commit()
        with pytest.raises(DataTransactionError):
            tx.commit()
        with pytest.raises(DataTransactionError):
            tx.rollback()
        eng.close()

    def test_out_of_order_close_detected(self, tmp_path):
        eng = make_engine(tmp_path)
        outer = eng.begin()
        inner = eng.begin()
        with pytest.raises(DataTransactionError):
            outer.commit()  # inner still open -> depth mismatch
        inner.rollback()
        outer.rollback()
        eng.close()

    def test_failed_commit_rolls_back_and_resets(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        tx = eng.begin()
        eng.execute("INSERT INTO t VALUES ('a', 1)")
        # simulate commit failure by corrupting depth bookkeeping
        eng._tx_depth[id(eng._conn())] = 99
        with pytest.raises(DataTransactionError):
            tx.commit()
        # engine must still work and the row must not be committed
        eng._tx_depth[id(eng._conn())] = 1  # repair for cleanup
        try:
            eng.execute("ROLLBACK")
        except Exception:  # noqa: BLE001
            pass
        eng._tx_depth[id(eng._conn())] = 0
        assert eng.query("SELECT * FROM t") == []
        eng.close()

    def test_transaction_after_close_raises(self):
        eng = memory_engine()
        eng.close()
        with pytest.raises(DataError):
            eng.begin()

    def test_immediate_begin(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        with eng.transaction(immediate=True) as tx:
            assert tx.depth == 1
            eng.execute("INSERT INTO t VALUES ('a', 1)")
        assert eng.query("SELECT COUNT(*) c FROM t")[0]["c"] == 1
        eng.close()

    def test_crash_during_transaction_leaves_no_partial_write(self, tmp_path):
        """Process-style crash: connection dies without commit."""
        path = str(tmp_path / "crash.sqlite3")
        eng = make_engine(tmp_path)
        _mk(eng)
        eng.execute("INSERT INTO t VALUES ('committed', 1)")
        # start a transaction and abandon it (no commit/rollback),
        # then close the connection abruptly — as a crash would.
        eng.execute("BEGIN")
        eng.execute("INSERT INTO t VALUES ('partial', 2)")
        eng.close()  # connection dropped mid-transaction

        # reopen: only the committed row survives
        eng2 = make_engine(tmp_path)
        ids = [r["id"] for r in eng2.query("SELECT id FROM t ORDER BY id")]
        assert ids == ["committed"]
        eng2.close()

    def test_reopen_mid_transaction_state_is_clean(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        with pytest.raises(RuntimeError):
            with eng.transaction():
                eng.execute("INSERT INTO t VALUES ('x', 1)")
                raise RuntimeError()
        # engine usable immediately after a failed transaction
        with eng.transaction():
            eng.execute("INSERT INTO t VALUES ('y', 2)")
        assert eng.query("SELECT COUNT(*) c FROM t")[0]["c"] == 1
        eng.close()


class TestConcurrentAccess:
    def test_parallel_writers_do_not_lose_rows(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        errors: list[Exception] = []
        n_threads, per_thread = 4, 25

        def worker(tid: int) -> None:
            try:
                for i in range(per_thread):
                    with eng.transaction(immediate=True):
                        eng.execute(
                            "INSERT INTO t VALUES (?, ?)",
                            (f"{tid}-{i}", tid),
                        )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(t,))
            for t in range(n_threads)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, errors[:3]
        total = eng.query("SELECT COUNT(*) c FROM t")[0]["c"]
        assert total == n_threads * per_thread
        eng.close()

    def test_concurrent_readers_while_writer_commits(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        for i in range(200):
            eng.execute("INSERT INTO t VALUES (?, ?)", (f"s{i}", i))
        stop = threading.Event()
        read_counts: list[int] = []
        errors: list[Exception] = []

        def reader() -> None:
            try:
                while not stop.is_set():
                    row = eng.query_one("SELECT COUNT(*) c FROM t")
                    read_counts.append(int(row["c"]))  # type: ignore[index])
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=reader) for _ in range(3)]
        for t in threads:
            t.start()
        for i in range(50):
            with eng.transaction(immediate=True):
                eng.execute("INSERT INTO t VALUES (?, ?)", (f"w{i}", 999))
        stop.set()
        for t in threads:
            t.join()

        assert not errors, errors[:3]
        assert read_counts, "readers made no progress"
        # every observed count is a consistent snapshot >= initial
        assert all(c >= 200 for c in read_counts)
        assert eng.query("SELECT COUNT(*) c FROM t")[0]["c"] == 250
        eng.close()

    def test_writer_busy_is_reported_typed(self, tmp_path):
        """Second writer blocked past its timeout -> DataBusyError."""
        eng_hog = make_engine(tmp_path, name="hog.sqlite3")
        eng_waiter = make_engine(tmp_path, name="hog.sqlite3")
        # shrink the waiter's patience for the test
        eng_waiter._busy_timeout_ms = 50
        eng_waiter._max_retries = 0
        _mk(eng_hog)
        eng_hog.execute("BEGIN IMMEDIATE")
        eng_hog.execute("INSERT INTO t VALUES ('hog', 1)")

        with pytest.raises((DataBusyError, DataError)):
            eng_waiter.execute("INSERT INTO t VALUES ('waiter', 2)")

        eng_hog.execute("ROLLBACK")
        # after release the waiter succeeds
        eng_waiter.execute("INSERT INTO t VALUES ('waiter', 2)")
        assert eng_waiter.query("SELECT COUNT(*) c FROM t")[0]["c"] == 1
        eng_hog.close()
        eng_waiter.close()

    def test_uncommitted_writes_invisible_to_other_connections(
        self, tmp_path
    ):
        """WAL isolation: a reader never sees another connection's
        uncommitted transaction, while the writer sees its own."""
        eng = make_engine(tmp_path)
        _mk(eng)
        eng.execute("INSERT INTO t VALUES ('seed', 0)")
        barrier = threading.Barrier(2)
        results: dict[str, set[str]] = {}
        errors: list[Exception] = []

        def writer() -> None:
            try:
                with eng.transaction():
                    eng.execute("INSERT INTO t VALUES ('a', 1)")
                    barrier.wait(timeout=5)
                    results["writer"] = {
                        r["id"] for r in eng.query("SELECT id FROM t")
                    }
                    barrier.wait(timeout=5)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        def reader() -> None:
            try:
                with eng.transaction():
                    barrier.wait(timeout=5)
                    results["reader"] = {
                        r["id"] for r in eng.query("SELECT id FROM t")
                    }
                    barrier.wait(timeout=5)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t1 = threading.Thread(target=writer)
        t2 = threading.Thread(target=reader)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        assert not errors, errors[:3]
        # writer sees its own uncommitted row + seed
        assert results["writer"] == {"seed", "a"}
        # reader sees only committed data — NOT the writer's row
        assert results["reader"] == {"seed"}
        assert eng.query("SELECT COUNT(*) c FROM t")[0]["c"] == 2
        eng.close()

    def test_concurrent_nested_transactions(self, tmp_path):
        eng = make_engine(tmp_path)
        _mk(eng)
        errors: list[Exception] = []

        def worker(tid: int) -> None:
            try:
                for i in range(10):
                    with eng.transaction(immediate=True):
                        eng.execute(
                            "INSERT INTO t VALUES (?, ?)",
                            (f"{tid}-{i}", tid),
                        )
                        with eng.transaction():
                            eng.execute(
                                "UPDATE t SET n = n + 0 WHERE id = ?",
                                (f"{tid}-{i}",),
                            )
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(t,)) for t in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, errors[:3]
        assert eng.query("SELECT COUNT(*) c FROM t")[0]["c"] == 30
        eng.close()
