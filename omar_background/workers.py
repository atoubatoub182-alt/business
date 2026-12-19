"""WorkerManager — supervised thread pool over persistent claims.

Concurrency model (documented honestly): worker threads are Python
threads sharing one process.  CPU-bound handlers do **not** get true
parallelism (GIL); the pool provides concurrent I/O overlap, bounded
parallelism and failure isolation.  Each task handler runs in its own
inner thread so timeouts are enforced at join boundaries — a timed
out thread cannot be force-killed; it is signalled cooperatively via
:class:`~omar_background.types.CancelToken` and abandoned after the
boundary (documented limitation).
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Mapping

from .errors import BackgroundError, StaleLeaseError, WorkerError
from .executor import TaskExecutor
from .models import BackgroundTask, new_id, utcnow_iso
from .queues import QueueManager
from .store import BackgroundStore
from .types import CancelToken, TaskStatus


class WorkerManager:
    def __init__(
        self,
        store: BackgroundStore,
        queues: QueueManager,
        executor: TaskExecutor,
        *,
        worker_count: int = 2,
        global_concurrency: int = 8,
        per_type_concurrency: int = 4,
        lease_seconds: float = 30.0,
        heartbeat_interval: float = 5.0,
        tick_interval: float = 0.05,
        aging_seconds: float = 30.0,
        aging_max_boost: int = 3,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        on_state_change: Callable[[str], None] | None = None,
    ) -> None:
        self._store = store
        self._queues = queues
        self._executor = executor
        self._count = int(worker_count)
        self._global_cap = int(global_concurrency)
        self._per_type_cap = int(per_type_concurrency)
        self._lease = float(lease_seconds)
        self._heartbeat = float(heartbeat_interval)
        self._tick = float(tick_interval)
        self._aging = float(aging_seconds)
        self._aging_boost = int(aging_max_boost)
        self._emit = emit or (lambda t, p: None)
        self._on_state_change = on_state_change

        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._pause = threading.Event()       # emergency pause
        self._cond = threading.Condition()
        self._active = 0
        self._active_lock = threading.Lock()
        self._running: dict[str, CancelToken] = {}   # task_id → token
        self._assigned: dict[str, str] = {}          # task_id → worker
        self._dispatch_log: list[dict[str, Any]] = []
        self._started = False
        self._claimed_total = 0
        self._shutdown_timeout = 10.0

    # -- lifecycle ---------------------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._started and not self._stop.is_set()

    def start(self, *, count: int | None = None) -> list[str]:
        if self._started:
            return [t.name for t in self._threads]
        n = int(count if count is not None else self._count)
        if n < 0:
            raise WorkerError("worker count must be >= 0")
        self._stop.clear()
        self._pause.clear()
        ids: list[str] = []
        for i in range(n):
            wid = f"wrk-{i}-{os.getpid()}"
            self._store.upsert_worker({
                "worker_id": wid, "state": "starting",
                "started_at": utcnow_iso(),
                "heartbeat_at": utcnow_iso(),
                "tasks_completed": 0, "tasks_failed": 0,
                "current_task_id": None, "last_error": None,
                "pid": os.getpid(), "version": 1})
            t = threading.Thread(target=self._loop, name=wid,
                                 args=(wid,), daemon=True)
            self._threads.append(t)
            t.start()
            ids.append(wid)
        self._started = True
        self._emit("background.workers_started", {
            "schema": "background.v1", "workers": len(ids)})
        return ids

    def stop(self, *, timeout: float | None = None) -> dict[str, Any]:
        if not self._started:
            return {"stopped": 0, "forced": 0}
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        grace = self._shutdown_timeout if timeout is None else timeout
        deadline = time.monotonic() + grace
        forced = 0
        for t in self._threads:
            remaining = max(0.1, deadline - time.monotonic())
            t.join(timeout=remaining)
            if t.is_alive():
                forced += 1
        # any still-running tasks get cooperative cancel + interrupt
        for task_id, token in list(self._running.items()):
            token.cancel()
        stopped = len(self._threads) - forced
        self._threads = []
        self._started = False
        for wid_row in self._store.list_workers():
            if wid_row["state"] in ("starting", "idle", "busy"):
                self._store.upsert_worker({
                    **{k: v for k, v in wid_row.items()
                       if k != "namespace"},
                    "state": "stopped"})
        self._emit("background.workers_stopped", {
            "schema": "background.v1", "stopped": stopped,
            "forced": forced})
        return {"stopped": stopped, "forced": forced}

    def pause_all(self) -> None:
        """Global emergency pause — dispatch stops, state preserved."""
        self._pause.set()
        self._emit("background.emergency_paused", {
            "schema": "background.v1"})

    def resume_all(self) -> None:
        self._pause.clear()
        with self._cond:
            self._cond.notify_all()
        self._emit("background.emergency_resumed", {
            "schema": "background.v1"})

    @property
    def paused(self) -> bool:
        return self._pause.is_set()

    def notify(self) -> None:
        """Wake workers after an enqueue (no busy polling)."""
        with self._cond:
            self._cond.notify_all()

    # -- main loop ---------------------------------------------------------
    def _loop(self, worker_id: str) -> None:
        self._store.upsert_worker({
            "worker_id": worker_id, "state": "idle",
            "started_at": utcnow_iso(), "heartbeat_at": utcnow_iso(),
            "tasks_completed": 0, "tasks_failed": 0,
            "current_task_id": None, "last_error": None,
            "pid": os.getpid(), "version": 1})
        while not self._stop.is_set():
            if self._pause.is_set():
                self._wait(self._tick * 10 or 0.1)
                continue
            try:
                with self._active_lock:
                    if self._active >= self._global_cap:
                        full = True
                    else:
                        self._active += 1
                        full = False
                if full:
                    self._wait(self._tick)
                    continue
                claimed = self._try_claim(worker_id)
                if claimed is None:
                    with self._active_lock:
                        self._active -= 1
                    self._wait(self._tick)
                    continue
                task, lease_token, reason = claimed
            except Exception as exc:  # noqa: BLE001 — isolate
                with self._active_lock:
                    self._active -= 1
                self._record_worker_error(worker_id, exc)
                self._wait(self._tick)
                continue

            self._run_one(worker_id, task, lease_token, reason)
            with self._active_lock:
                self._active -= 1
        # loop exit → mark stopped once
        row = None
        for r in self._store.list_workers():
            if r["worker_id"] == worker_id:
                row = r
                break
        if row is not None and row["state"] != "stopped":
            self._store.upsert_worker({
                **{k: v for k, v in row.items() if k != "namespace"},
                "state": "stopped" if self._stop.is_set() else row[
                    "state"]})

    def _wait(self, timeout: float) -> None:
        with self._cond:
            if not self._stop.is_set():
                self._cond.wait(timeout=timeout)

    def _try_claim(self, worker_id: str
                   ) -> tuple[BackgroundTask, str, str] | None:
        # global + per-queue fairness: rotate candidate queues
        queue_ids = self._queues.dispatchable_queue_ids()
        if not queue_ids:
            return None
        row = self._store.pick_next_task(
            queue_ids=queue_ids, global_cap=self._global_cap,
            per_type_cap=self._per_type_cap,
            aging_seconds=self._aging,
            aging_max_boost=self._aging_boost)
        if row is None:
            return None
        # per-queue concurrency
        qrow = self._store.get_queue_row(row["queue_id"])
        if qrow is not None and int(qrow.get("max_concurrency") or 0) > 0:
            if self._store.active_count(
                    queue_id=row["queue_id"]) >= int(
                    qrow["max_concurrency"]):
                return None
        task_id = row["task_id"]
        lease_token = new_id("lease")
        try:
            task = self._store.claim_task(
                task_id, worker_id=worker_id,
                lease_token=lease_token, lease_seconds=self._lease,
                per_type_cap=self._per_type_cap,
                per_queue_cap=int(qrow.get("max_concurrency") or 0)
                if qrow is not None else 0)
        except StaleLeaseError:
            return None
        except BackgroundError:
            return None   # capacity raced — next dispatch attempt
        self._claimed_total += 1
        entry = {"worker_id": worker_id, "task_id": task_id,
                 "task_type": task.task_type,
                 "queue_id": task.queue_id,
                 "reason": row.get("selection_reason", ""),
                 "at": utcnow_iso()}
        self._dispatch_log.append(entry)
        if len(self._dispatch_log) > 200:
            del self._dispatch_log[:100]
        return task, lease_token, row.get("selection_reason", "")

    def _run_one(self, worker_id: str, task: BackgroundTask,
                 lease_token: str, reason: str) -> None:
        cancel = CancelToken.create()
        self._running[task.task_id] = cancel
        self._assigned[task.task_id] = worker_id
        self._store.upsert_worker({
            "worker_id": worker_id, "state": "busy",
            "started_at": utcnow_iso(), "heartbeat_at": utcnow_iso(),
            "tasks_completed": 0, "tasks_failed": 0,
            "current_task_id": task.task_id, "last_error": None,
            "pid": os.getpid(), "version": 1})
        heartbeat_stop = threading.Event()

        def _hb() -> None:
            while not heartbeat_stop.wait(self._heartbeat):
                self._store.heartbeat(
                    task.task_id, lease_token=lease_token,
                    lease_seconds=self._lease)
                row = None
                for r in self._store.list_workers():
                    if r["worker_id"] == worker_id:
                        row = r
                        break
                if row is not None:
                    self._store.upsert_worker({
                        **{k: v for k, v in row.items()
                           if k != "namespace"},
                        "heartbeat_at": utcnow_iso()})

        hb_thread = threading.Thread(target=_hb, daemon=True,
                                     name=f"hb-{worker_id}")
        hb_thread.start()
        try:
            outcome = self._executor.execute(
                task, worker_id=worker_id, lease_token=lease_token,
                cancel_token=cancel, selection_reason=reason)
        except StaleLeaseError as exc:
            self._record_worker_error(worker_id, exc)
            outcome = None
        except Exception as exc:  # noqa: BLE001 — failure isolation
            self._record_worker_error(worker_id, exc)
            outcome = None
        finally:
            heartbeat_stop.set()
            self._running.pop(task.task_id, None)
            self._assigned.pop(task.task_id, None)
        # refresh worker stats
        row = None
        for r in self._store.list_workers():
            if r["worker_id"] == worker_id:
                row = r
                break
        if row is not None:
            completed = int(row.get("tasks_completed", 0))
            failed = int(row.get("tasks_failed", 0))
            if outcome is not None and outcome.status is \
                    TaskStatus.SUCCEEDED:
                completed += 1
            elif outcome is not None:
                failed += 1
            self._store.upsert_worker({
                **{k: v for k, v in row.items() if k != "namespace"},
                "state": "idle", "heartbeat_at": utcnow_iso(),
                "current_task_id": None,
                "tasks_completed": completed,
                "tasks_failed": failed})
        self._notify_state()

    def _record_worker_error(self, worker_id: str,
                             exc: BaseException) -> None:
        row = None
        for r in self._store.list_workers():
            if r["worker_id"] == worker_id:
                row = r
                break
        payload = {"worker_id": worker_id,
                   "error": f"{type(exc).__name__}: {exc}"[:300]}
        if row is not None:
            self._store.upsert_worker({
                **{k: v for k, v in row.items() if k != "namespace"},
                "last_error": payload["error"],
                "heartbeat_at": utcnow_iso()})
        self._emit("background.worker_error", {
            "schema": "background.v1", **payload})

    def _notify_state(self) -> None:
        if self._on_state_change is not None:
            try:
                self._on_state_change("tick")
            except Exception:  # noqa: BLE001
                pass

    # -- cancellation ------------------------------------------------------
    def cancel_task(self, task_id: str) -> str:
        """Request cancellation; cooperative for running work."""
        task = self._store.get_task(task_id)
        if task is None:
            raise BackgroundError(f"task not found: {task_id}")
        updated = self._store.request_cancel(task_id)
        token = self._running.get(task_id)
        if token is not None:
            token.cancel()
        return updated.status.value

    # -- inspection --------------------------------------------------------
    def status(self) -> dict[str, Any]:
        workers = self._store.list_workers()
        active = sum(1 for w in workers if w["state"] == "busy")
        idle = sum(1 for w in workers if w["state"] == "idle")
        failed = sum(1 for w in workers if w["state"] == "failed"
                     or w.get("last_error"))
        return {
            "workers": len(workers),
            "configured": self._count,
            "active": active, "idle": idle, "failed": failed,
            "threads_alive": sum(1 for t in self._threads
                                 if t.is_alive()),
            "started": self._started,
            "paused": self.paused,
            "global_concurrency": self._global_cap,
            "per_type_concurrency": self._per_type_cap,
            "claimed_total": self._claimed_total,
            "in_flight": len(self._running),
            "utilization": (round(active / max(1, len(workers)), 3)
                            if workers else 0.0),
            "dispatch_log": list(self._dispatch_log[-20:]),
        }

    def worker_records(self) -> list[dict[str, Any]]:
        return self._store.list_workers()
