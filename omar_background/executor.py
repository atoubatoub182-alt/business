"""Task execution pipeline — ownership, fencing, timeouts, results.

One task failure never corrupts the engine: each execution runs in a
controlled boundary (registered handler only, validated payload,
lease-pinned state mutations, bounded timeout, cooperative cancel).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from .errors import (
    CancellationError,
    HandlerNotRegisteredError,
    StaleLeaseError,
    TaskTimeoutError,
    TaskValidationError,
)
from .models import (
    BackgroundTask,
    TaskAttempt,
    epoch_of,
    new_id,
    now_epoch,
    utcnow_iso,
)
from .registry import TaskContext, TaskRegistry
from .retry import classify_failure, decide_retry, retry_after_of
from .store import BackgroundStore
from .types import (
    FailureCategory,
    Priority,
    RetryPolicy,
    SideEffect,
    TaskStatus,
    TimeoutPolicy,
)


@dataclass
class ExecutionOutcome:
    task_id: str
    status: TaskStatus
    attempt_no: int
    error_category: str | None = None
    error_message: str | None = None
    retry_delay: float | None = None
    result_summary: str | None = None
    selection_reason: str | None = None


class TaskExecutor:
    """Executes one claimed task to a durable terminal/queued state."""

    def __init__(
        self,
        store: BackgroundStore,
        registry: TaskRegistry,
        *,
        services: Mapping[str, Any] | None = None,
        inline_result_limit: int = 8192,
        storage: Any | None = None,
        on_terminal: Callable[[BackgroundTask], None] | None = None,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
        random_fn: Callable[[], float] | None = None,
    ) -> None:
        self._store = store
        self._registry = registry
        # keep the mapping AS-IS: a lazy mapping resolves services at
        # execution time (module init order must not hide adapters)
        self._services = services if services is not None else {}
        self._inline_limit = int(inline_result_limit)
        self._storage = storage
        self._on_terminal = on_terminal
        self._emit = emit or (lambda t, p: None)
        self._random = random_fn
        self._executed = 0
        self._failed = 0

    # ------------------------------------------------------------------
    def execute(self, task: BackgroundTask, *, worker_id: str,
                lease_token: str, cancel_token: Any,
                selection_reason: str | None = None
                ) -> ExecutionOutcome:
        gen = task.execution_generation
        attempt_no = task.attempt_count + 1
        attempt = TaskAttempt.create(
            task.task_id, attempt_no, worker_id,
            lease_token=lease_token, execution_generation=gen)
        self._store.add_attempt(attempt)
        started = time.monotonic()

        # CLAIMED → RUNNING (fenced)
        try:
            task = self._store.transition(
                task.task_id, TaskStatus.RUNNING, actor=worker_id,
                reason="execution started",
                lease_token=lease_token, generation=gen,
                expected=[TaskStatus.CLAIMED],
                fields={"attempt_count": attempt_no,
                        "heartbeat_at": utcnow_iso()})
        except StaleLeaseError:
            self._store.finish_attempt(
                attempt.attempt_id, outcome="stale_lease",
                error_category=FailureCategory.WORKER_FAILURE.value,
                error_message="lost ownership before running")
            return ExecutionOutcome(
                task.task_id, TaskStatus.CLAIMED, attempt_no,
                error_category=FailureCategory.WORKER_FAILURE.value,
                error_message="stale lease at RUNNING transition")

        result: Any = None
        error: BaseException | None = None
        timed_out = False

        # resolve + validate BEFORE running (registered handlers only)
        try:
            spec = self._registry.get(task.task_type,
                                     task.handler_version)
            payload = self._registry.validate_payload(
                task.task_type, dict(task.payload),
                version=spec.version)
        except (HandlerNotRegisteredError, TaskValidationError) as exc:
            error = exc
            payload = dict(task.payload)
            spec = None

        if error is None:
            deadline = now_epoch() + int(task.timeout_seconds) \
                if task.timeout_seconds > 0 else 0
            ctx = TaskContext(
                task_id=task.task_id, task_type=task.task_type,
                attempt=attempt_no, worker_id=worker_id,
                correlation_id=task.correlation_id,
                workflow_id=task.workflow_id,
                cancel_token=cancel_token,
                deadline_epoch=deadline,
                services=self._services,
                _heartbeat=lambda: self._store.heartbeat(
                    task.task_id, lease_token=lease_token,
                    lease_seconds=30.0) or True)
            holder: dict[str, Any] = {}

            def _run() -> None:
                try:
                    holder["result"] = spec.handler(payload, ctx)
                except BaseException as exc:  # noqa: BLE001
                    holder["error"] = exc

            # pre-cancel check (cooperative)
            if cancel_token is not None and cancel_token.cancelled:
                error = CancellationError("cancelled before start")
            else:
                t = threading.Thread(
                    target=_run, name=f"task-{task.task_id[:12]}",
                    daemon=True)
                t.start()
                t.join(timeout=task.timeout_seconds
                       if task.timeout_seconds > 0 else None)
                if t.is_alive():
                    timed_out = True
                    if cancel_token is not None:
                        cancel_token.cancel()   # signal cooperative exit
                    error = TaskTimeoutError(
                        f"execution exceeded "
                        f"{task.timeout_seconds}s",
                        context={"task_id": task.task_id,
                                 "timeout_seconds":
                                     task.timeout_seconds})
                elif "error" in holder:
                    error = holder["error"]
                else:
                    result = holder.get("result")

        duration_ms = int((time.monotonic() - started) * 1000)

        # cancellation raced with completion?
        fresh = self._store.get_task(task.task_id) or task
        if fresh.cancel_requested and not timed_out and error is None \
                and not isinstance(error, CancellationError):
            # result exists — record success (cancel arrived too late)
            pass

        if error is None and not timed_out:
            return self._succeed(task, result, attempt, worker_id,
                                 lease_token, gen, duration_ms,
                                 selection_reason)

        # failure path
        if isinstance(error, CancellationError) or (
                fresh.cancel_requested and error is not None):
            return self._cancel_during_run(
                task, attempt, worker_id, lease_token, gen,
                duration_ms, str(error or "cancelled"))

        return self._fail(
            task, error or TaskValidationError("unknown failure"),
            attempt, worker_id, lease_token, gen, duration_ms,
            timed_out=timed_out, selection_reason=selection_reason)

    # ------------------------------------------------------------------
    def _succeed(self, task: BackgroundTask, result: Any,
                 attempt: TaskAttempt, worker_id: str,
                 lease_token: str, gen: int, duration_ms: int,
                 selection_reason: str | None) -> ExecutionOutcome:
        ref, summary = self._persist_result(task.task_id, result)
        fields: dict[str, Any] = {
            "completed_at": utcnow_iso(),
            "result_ref": ref, "result_summary": summary,
            "error_category": None, "error_message": None,
            "lease_token": None, "lease_owner": None,
            "lease_expires_at": None, "lease_expires_epoch": None,
            "next_retry_at": None, "next_retry_epoch": None,
        }
        task = self._store.transition(
            task.task_id, TaskStatus.SUCCEEDED, actor=worker_id,
            reason="handler returned", lease_token=lease_token,
            generation=gen, expected=[TaskStatus.RUNNING,
                                      TaskStatus.CANCEL_REQUESTED],
            fields=fields)
        self._store.finish_attempt(
            attempt.attempt_id, outcome="succeeded",
            duration_ms=duration_ms)
        self._executed += 1
        self._emit("background.task_succeeded", {
            "schema": "background.v1", "task_id": task.task_id,
            "task_type": task.task_type, "attempt": attempt.attempt_no,
            "duration_ms": duration_ms,
            "worker_id": worker_id,
            "selection_reason": selection_reason})
        if self._on_terminal is not None:
            try:
                self._on_terminal(task)
            except Exception:  # noqa: BLE001 — isolation
                pass
        return ExecutionOutcome(
            task.task_id, TaskStatus.SUCCEEDED, attempt.attempt_no,
            result_summary=summary, selection_reason=selection_reason)

    def _fail(self, task: BackgroundTask, error: BaseException,
              attempt: TaskAttempt, worker_id: str, lease_token: str,
              gen: int, duration_ms: int, *, timed_out: bool,
              selection_reason: str | None) -> ExecutionOutcome:
        category = (FailureCategory.TIMEOUT if timed_out
                    else classify_failure(error))
        message = f"{type(error).__name__}: {error}"[:900]
        policy = task.retry_policy or RetryPolicy()
        decision = decide_retry(
            attempt_no=attempt.attempt_no,
            max_attempts=task.max_attempts, policy=policy,
            category=category,
            retry_after_seconds=(retry_after_of(error)
                                 if not timed_out else None),
            side_effect=task.side_effect,
            random_fn=self._random)
        self._store.finish_attempt(
            attempt.attempt_id,
            outcome=("timeout" if timed_out else "failed"),
            error_category=category.value,
            error_message=message, duration_ms=duration_ms)
        self._failed += 1

        base_fields: dict[str, Any] = {
            "error_category": category.value,
            "error_message": message,
            "lease_token": None, "lease_owner": None,
            "lease_expires_at": None, "lease_expires_epoch": None,
            "heartbeat_at": utcnow_iso(),
        }

        if decision.action == "retry":
            delay = decision.delay_seconds
            import datetime as _dt
            nxt = (_dt.datetime.now(_dt.timezone.utc)
                   + _dt.timedelta(seconds=delay)).isoformat(
                       timespec="seconds")
            task = self._store.transition(
                task.task_id, TaskStatus.RETRY_WAIT, actor=worker_id,
                reason=decision.reason, lease_token=lease_token,
                generation=gen,
                expected=[TaskStatus.RUNNING,
                          TaskStatus.CANCEL_REQUESTED],
                fields={**base_fields, "next_retry_at": nxt,
                        "next_retry_epoch": epoch_of(nxt),
                        "completed_at": None})
            self._emit("background.task_retry_scheduled", {
                "schema": "background.v1", "task_id": task.task_id,
                "attempt": attempt.attempt_no, "delay_seconds": delay,
                "category": category.value,
                "reason": decision.reason})
            return ExecutionOutcome(
                task.task_id, TaskStatus.RETRY_WAIT, attempt.attempt_no,
                error_category=category.value, error_message=message,
                retry_delay=delay, selection_reason=selection_reason)

        if decision.action == "cancel":
            task = self._store.transition(
                task.task_id, TaskStatus.CANCELLED, actor=worker_id,
                reason="cancelled during execution",
                lease_token=lease_token, generation=gen,
                expected=[TaskStatus.RUNNING,
                          TaskStatus.CANCEL_REQUESTED],
                fields={**base_fields, "completed_at": utcnow_iso()})
            self._finish_cancel(task, attempt, duration_ms)
            return ExecutionOutcome(
                task.task_id, TaskStatus.CANCELLED, attempt.attempt_no,
                error_category=category.value, error_message=message,
                selection_reason=selection_reason)

        # fail or dead-letter
        if decision.action == "dead_letter":
            task = self._store.transition(
                task.task_id, TaskStatus.DEAD_LETTERED,
                actor=worker_id, reason=decision.reason,
                lease_token=lease_token, generation=gen,
                expected=[TaskStatus.RUNNING,
                          TaskStatus.CANCEL_REQUESTED],
                fields={**base_fields, "completed_at": utcnow_iso()})
            self._dead_letter(task, category, message, decision.reason)
            return ExecutionOutcome(
                task.task_id, TaskStatus.DEAD_LETTERED,
                attempt.attempt_no, error_category=category.value,
                error_message=message, selection_reason=selection_reason)

        task = self._store.transition(
            task.task_id, TaskStatus.FAILED, actor=worker_id,
            reason=decision.reason, lease_token=lease_token,
            generation=gen,
            expected=[TaskStatus.RUNNING, TaskStatus.CANCEL_REQUESTED],
            fields={**base_fields, "completed_at": utcnow_iso()})
        self._emit("background.task_failed", {
            "schema": "background.v1", "task_id": task.task_id,
            "task_type": task.task_type, "category": category.value,
            "error": message, "attempt": attempt.attempt_no,
            "reason": decision.reason})
        if self._on_terminal is not None:
            try:
                self._on_terminal(task)
            except Exception:  # noqa: BLE001
                pass
        return ExecutionOutcome(
            task.task_id, TaskStatus.FAILED, attempt.attempt_no,
            error_category=category.value, error_message=message,
            selection_reason=selection_reason)

    def _cancel_during_run(self, task: BackgroundTask,
                           attempt: TaskAttempt, worker_id: str,
                           lease_token: str, gen: int,
                           duration_ms: int,
                           message: str) -> ExecutionOutcome:
        task = self._store.transition(
            task.task_id, TaskStatus.CANCELLED, actor=worker_id,
            reason="cancelled during execution",
            lease_token=lease_token, generation=gen,
            expected=[TaskStatus.RUNNING,
                      TaskStatus.CANCEL_REQUESTED],
            fields={"completed_at": utcnow_iso(),
                    "error_category": "cancellation",
                    "error_message": message[:900],
                    "lease_token": None, "lease_owner": None,
                    "lease_expires_at": None,
                    "lease_expires_epoch": None})
        self._finish_cancel(task, attempt, duration_ms)
        return ExecutionOutcome(
            task.task_id, TaskStatus.CANCELLED, attempt.attempt_no,
            error_category=FailureCategory.CANCELLATION.value,
            error_message=message)

    def _finish_cancel(self, task: BackgroundTask,
                       attempt: TaskAttempt, duration_ms: int
                       ) -> None:
        self._store.finish_attempt(
            attempt.attempt_id, outcome="cancelled",
            error_category=FailureCategory.CANCELLATION.value,
            duration_ms=duration_ms)
        self._emit("background.task_cancelled", {
            "schema": "background.v1", "task_id": task.task_id,
            "task_type": task.task_type})

    def _dead_letter(self, task: BackgroundTask,
                     category: FailureCategory, message: str,
                     reason: str) -> None:
        from .models import DeadLetter
        dl = DeadLetter.create(
            "task", task.task_id, reason, category.value,
            payload={"task_type": task.task_type,
                     "attempt": task.attempt_count,
                     "error": message})
        self._store.add_dead_letter({
            "dlq_id": dl.dlq_id, "object_type": dl.object_type,
            "object_id": dl.object_id, "reason": dl.reason,
            "error_category": dl.error_category,
            "payload_json": __import__("json").dumps(
                dict(dl.payload), sort_keys=True, default=str),
            "created_at": dl.created_at, "retried": 0,
            "version": 1})
        self._emit("background.task_dead_lettered", {
            "schema": "background.v1", "task_id": task.task_id,
            "category": category.value, "reason": reason})

    def _persist_result(self, task_id: str, result: Any
                        ) -> tuple[str | None, str | None]:
        ref = None
        if self._storage is not None and result is not None:
            import json as _json
            raw = _json.dumps(result, sort_keys=True, default=str)
            if len(raw.encode("utf-8")) > self._inline_limit:
                try:
                    stored = self._storage.put(
                        f"background/results/{task_id}.json",
                        raw.encode("utf-8"))
                    ref = (stored if isinstance(stored, str)
                           else getattr(stored, "uri", None)
                           or getattr(stored, "key", None)
                           or f"storage://background/results/"
                              f"{task_id}.json")
                except Exception:  # noqa: BLE001 — fall back inline
                    ref = None
        return self._store.store_result(
            task_id, result=result, inline_limit=self._inline_limit,
            ref=ref)

    # -- one-shot retry promotion (scheduler/recovery uses this) ----------
    def promote_retry_wait(self, task: BackgroundTask, *, actor: str
                           ) -> BackgroundTask:
        return self._store.transition(
            task.task_id, TaskStatus.QUEUED, actor=actor,
            reason="retry window elapsed",
            expected=[TaskStatus.RETRY_WAIT],
            fields={"next_retry_at": None, "next_retry_epoch": None})

    @property
    def stats(self) -> dict[str, Any]:
        return {"executed": self._executed, "failed": self._failed}
