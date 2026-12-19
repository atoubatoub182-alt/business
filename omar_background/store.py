"""Background persistence over ``omar_data`` (no second engine).

15 logical tables + atomic conditional updates (claim / lease /
fencing) through the shared ``data.database`` engine.  All writes
are namespaced; ids are stable; queries are bounded and indexed.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Mapping, Sequence

from omar_data.types import (
    ColumnDef,
    FilterSpec,
    IndexDef,
    SortSpec,
    TableSchema,
)

from .errors import (
    BackgroundError,
    QueueNotFoundError,
    StaleLeaseError,
    TaskStateError,
)
from .models import (
    BackgroundTask,
    DeadLetter,
    TaskAttempt,
    TaskTransition,
    epoch_of,
    iso,
    now_epoch,
    utcnow_iso,
)
from .types import (
    ACTIVE_STATUSES,
    QueueState,
    TaskStatus,
    check_transition,
)

MAX_PAGE = 500


def _t(name: str, *cols: ColumnDef, indexes: Sequence[IndexDef] = ()
       ) -> TableSchema:
    return TableSchema(
        name=name,
        columns=(ColumnDef("namespace", "TEXT", nullable=False), *cols),
        indexes=tuple(indexes),
    )


SCHEMAS: tuple[TableSchema, ...] = (
    _t("bg_tasks",
       ColumnDef("task_id", "TEXT", primary_key=True),
       ColumnDef("task_type", "TEXT", nullable=False),
       ColumnDef("handler_version", "TEXT", nullable=False),
       ColumnDef("queue_id", "TEXT", nullable=False),
       ColumnDef("status", "TEXT", nullable=False),
       ColumnDef("priority", "INTEGER", nullable=False, default=2),
       ColumnDef("payload_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("payload_schema_version", "TEXT", nullable=False,
                 default="1"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("created_epoch", "INTEGER", nullable=False, default=0),
       ColumnDef("scheduled_at", "TEXT"),
       ColumnDef("scheduled_epoch", "INTEGER"),
       ColumnDef("started_at", "TEXT"),
       ColumnDef("completed_at", "TEXT"),
       ColumnDef("heartbeat_at", "TEXT"),
       ColumnDef("timeout_seconds", "REAL", nullable=False, default=300),
       ColumnDef("retry_policy_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("attempt_count", "INTEGER", nullable=False, default=0),
       ColumnDef("max_attempts", "INTEGER", nullable=False, default=3),
       ColumnDef("idempotency_key", "TEXT"),
       ColumnDef("correlation_id", "TEXT"),
       ColumnDef("parent_task_id", "TEXT"),
       ColumnDef("workflow_id", "TEXT"),
       ColumnDef("workflow_node_id", "TEXT"),
       ColumnDef("schedule_id", "TEXT"),
       ColumnDef("side_effect", "TEXT", nullable=False, default="idempotent"),
       ColumnDef("execution_metadata_json", "TEXT", nullable=False,
                 default="{}"),
       ColumnDef("result_ref", "TEXT"),
       ColumnDef("result_summary", "TEXT"),
       ColumnDef("error_category", "TEXT"),
       ColumnDef("error_message", "TEXT"),
       ColumnDef("cancel_requested", "INTEGER", nullable=False, default=0),
       ColumnDef("lease_token", "TEXT"),
       ColumnDef("lease_owner", "TEXT"),
       ColumnDef("lease_expires_at", "TEXT"),
       ColumnDef("lease_expires_epoch", "INTEGER"),
       ColumnDef("execution_generation", "INTEGER", nullable=False,
                 default=0),
       ColumnDef("next_retry_at", "TEXT"),
       ColumnDef("next_retry_epoch", "INTEGER"),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(
           IndexDef(("status",)),
           IndexDef(("queue_id", "status")),
           IndexDef(("task_type", "status")),
           IndexDef(("idempotency_key",), unique=False),
           IndexDef(("created_epoch",)),
           IndexDef(("next_retry_epoch",)),
           IndexDef(("lease_expires_epoch",)),
           IndexDef(("workflow_id",)),
           IndexDef(("schedule_id",)),
           IndexDef(("correlation_id",)),
       )),
    _t("bg_task_attempts",
       ColumnDef("attempt_id", "TEXT", primary_key=True),
       ColumnDef("task_id", "TEXT", nullable=False),
       ColumnDef("attempt_no", "INTEGER", nullable=False),
       ColumnDef("worker_id", "TEXT", nullable=False),
       ColumnDef("started_at", "TEXT", nullable=False),
       ColumnDef("finished_at", "TEXT"),
       ColumnDef("outcome", "TEXT"),
       ColumnDef("error_category", "TEXT"),
       ColumnDef("error_message", "TEXT"),
       ColumnDef("duration_ms", "INTEGER"),
       ColumnDef("lease_token", "TEXT"),
       ColumnDef("execution_generation", "INTEGER", default=0),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("task_id",)),)),
    _t("bg_task_transitions",
       ColumnDef("transition_id", "TEXT", primary_key=True),
       ColumnDef("task_id", "TEXT", nullable=False),
       ColumnDef("from_status", "TEXT", nullable=False),
       ColumnDef("to_status", "TEXT", nullable=False),
       ColumnDef("at", "TEXT", nullable=False),
       ColumnDef("actor", "TEXT", nullable=False, default="system"),
       ColumnDef("reason", "TEXT"),
       ColumnDef("generation", "INTEGER", default=0),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("task_id",)), IndexDef(("at",)))),
    _t("bg_results",
       ColumnDef("task_id", "TEXT", primary_key=True),
       ColumnDef("result_json", "TEXT"),
       ColumnDef("result_ref", "TEXT"),
       ColumnDef("stored_at", "TEXT", nullable=False),
       ColumnDef("size_bytes", "INTEGER", nullable=False, default=0),
       ColumnDef("version", "INTEGER", nullable=False, default=1)),
    _t("bg_queues",
       ColumnDef("queue_id", "TEXT", primary_key=True),
       ColumnDef("name", "TEXT", nullable=False),
       ColumnDef("state", "TEXT", nullable=False, default="active"),
       ColumnDef("capacity", "INTEGER", nullable=False, default=1000),
       ColumnDef("priority", "INTEGER", nullable=False, default=2),
       ColumnDef("weight", "REAL", nullable=False, default=1.0),
       ColumnDef("max_concurrency", "INTEGER", nullable=False, default=0),
       ColumnDef("max_payload_bytes", "INTEGER", nullable=False,
                 default=65536),
       ColumnDef("description", "TEXT"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("served_counter", "INTEGER", nullable=False, default=0),
       ColumnDef("version", "INTEGER", nullable=False, default=1)),
    _t("bg_workers",
       ColumnDef("worker_id", "TEXT", primary_key=True),
       ColumnDef("state", "TEXT", nullable=False, default="starting"),
       ColumnDef("started_at", "TEXT", nullable=False),
       ColumnDef("heartbeat_at", "TEXT", nullable=False),
       ColumnDef("tasks_completed", "INTEGER", nullable=False, default=0),
       ColumnDef("tasks_failed", "INTEGER", nullable=False, default=0),
       ColumnDef("current_task_id", "TEXT"),
       ColumnDef("last_error", "TEXT"),
       ColumnDef("pid", "INTEGER", default=0),
       ColumnDef("version", "INTEGER", nullable=False, default=1)),
    _t("bg_schedules",
       ColumnDef("schedule_id", "TEXT", primary_key=True),
       ColumnDef("name", "TEXT", nullable=False),
       ColumnDef("task_type", "TEXT", nullable=False),
       ColumnDef("kind", "TEXT", nullable=False),
       ColumnDef("state", "TEXT", nullable=False, default="enabled"),
       ColumnDef("payload_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("queue_id", "TEXT", nullable=False, default="default"),
       ColumnDef("priority", "INTEGER", nullable=False, default=2),
       ColumnDef("interval_seconds", "INTEGER"),
       ColumnDef("hour", "INTEGER"),
       ColumnDef("minute", "INTEGER", default=0),
       ColumnDef("weekday", "INTEGER"),
       ColumnDef("timezone_name", "TEXT", nullable=False, default="UTC"),
       ColumnDef("next_run_at", "TEXT"),
       ColumnDef("next_run_epoch", "INTEGER"),
       ColumnDef("last_run_at", "TEXT"),
       ColumnDef("last_status", "TEXT"),
       ColumnDef("missed_policy", "TEXT", nullable=False, default="skip"),
       ColumnDef("max_concurrent", "INTEGER", nullable=False, default=1),
       ColumnDef("max_catchup", "INTEGER", nullable=False, default=5),
       ColumnDef("catchup_count", "INTEGER", nullable=False, default=0),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("updated_at", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("state",)), IndexDef(("next_run_epoch",)))),
    _t("bg_schedule_runs",
       ColumnDef("run_id", "TEXT", primary_key=True),
       ColumnDef("schedule_id", "TEXT", nullable=False),
       ColumnDef("planned_at", "TEXT", nullable=False),
       ColumnDef("planned_epoch", "INTEGER", default=0),
       ColumnDef("fired_at", "TEXT"),
       ColumnDef("status", "TEXT", nullable=False, default="pending"),
       ColumnDef("task_id", "TEXT"),
       ColumnDef("note", "TEXT"),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("schedule_id", "planned_epoch")),)),
    _t("bg_workflows",
       ColumnDef("workflow_id", "TEXT", primary_key=True),
       ColumnDef("workflow_type", "TEXT", nullable=False),
       ColumnDef("wf_version", "TEXT", nullable=False, default="1"),
       ColumnDef("status", "TEXT", nullable=False, default="pending"),
       ColumnDef("input_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("failure_policy", "TEXT", nullable=False,
                 default="stop_on_failure"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("started_at", "TEXT"),
       ColumnDef("completed_at", "TEXT"),
       ColumnDef("output_json", "TEXT"),
       ColumnDef("error_message", "TEXT"),
       ColumnDef("deadline_at", "TEXT"),
       ColumnDef("cancel_requested", "INTEGER", nullable=False, default=0),
       ColumnDef("recovery_count", "INTEGER", nullable=False, default=0),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("status",)),)),
    _t("bg_workflow_nodes",
       ColumnDef("node_id", "TEXT", primary_key=True),
       ColumnDef("workflow_id", "TEXT", nullable=False),
       ColumnDef("node_key", "TEXT", nullable=False),
       ColumnDef("task_type", "TEXT", nullable=False),
       ColumnDef("status", "TEXT", nullable=False, default="pending"),
       ColumnDef("payload_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("condition_json", "TEXT"),
       ColumnDef("depends_on_json", "TEXT", nullable=False, default="[]"),
       ColumnDef("task_id", "TEXT"),
       ColumnDef("result_json", "TEXT"),
       ColumnDef("fan_out_field", "TEXT"),
       ColumnDef("max_fan_out", "INTEGER", default=0),
       ColumnDef("queue_id", "TEXT", default="default"),
       ColumnDef("priority", "INTEGER", default=2),
       ColumnDef("compensation_type", "TEXT"),
       ColumnDef("attempts", "INTEGER", nullable=False, default=0),
       ColumnDef("updated_at", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("workflow_id", "status")),
                IndexDef(("task_id",)))),
    _t("bg_outbox",
       ColumnDef("outbox_id", "TEXT", primary_key=True),
       ColumnDef("topic", "TEXT", nullable=False),
       ColumnDef("payload_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("source", "TEXT", nullable=False, default="background"),
       ColumnDef("status", "TEXT", nullable=False, default="pending"),
       ColumnDef("attempts", "INTEGER", nullable=False, default=0),
       ColumnDef("max_attempts", "INTEGER", nullable=False, default=5),
       ColumnDef("next_attempt_at", "TEXT"),
       ColumnDef("next_attempt_epoch", "INTEGER", default=0),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("delivered_at", "TEXT"),
       ColumnDef("last_error", "TEXT"),
       ColumnDef("correlation_id", "TEXT"),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("status", "next_attempt_epoch")),
                IndexDef(("topic",)))),
    _t("bg_outbox_attempts",
       ColumnDef("attempt_row_id", "TEXT", primary_key=True),
       ColumnDef("outbox_id", "TEXT", nullable=False),
       ColumnDef("attempt_no", "INTEGER", nullable=False),
       ColumnDef("at", "TEXT", nullable=False),
       ColumnDef("outcome", "TEXT", nullable=False),
       ColumnDef("error", "TEXT"),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("outbox_id",)),)),
    _t("bg_dead_letters",
       ColumnDef("dlq_id", "TEXT", primary_key=True),
       ColumnDef("object_type", "TEXT", nullable=False),
       ColumnDef("object_id", "TEXT", nullable=False),
       ColumnDef("reason", "TEXT", nullable=False),
       ColumnDef("error_category", "TEXT", nullable=False),
       ColumnDef("payload_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("retried", "INTEGER", nullable=False, default=0),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("object_type",)),
                IndexDef(("object_id",)))),
    _t("bg_routes",
       ColumnDef("route_id", "TEXT", primary_key=True),
       ColumnDef("topic_pattern", "TEXT", nullable=False),
       ColumnDef("task_type", "TEXT", nullable=False),
       ColumnDef("enabled", "INTEGER", nullable=False, default=1),
       ColumnDef("payload_path", "TEXT", default=""),
       ColumnDef("guarantee", "TEXT", nullable=False,
                 default="at_least_once"),
       ColumnDef("created_at", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1)),
    _t("bg_audit",
       ColumnDef("audit_id", "TEXT", primary_key=True),
       ColumnDef("action", "TEXT", nullable=False),
       ColumnDef("object_type", "TEXT"),
       ColumnDef("object_id", "TEXT"),
       ColumnDef("actor", "TEXT", nullable=False, default="system"),
       ColumnDef("detail_json", "TEXT", nullable=False, default="{}"),
       ColumnDef("at", "TEXT", nullable=False),
       ColumnDef("version", "INTEGER", nullable=False, default=1),
       indexes=(IndexDef(("action",)), IndexDef(("object_id",)))),
)


class BackgroundStore:
    """Namespaced persistence facade (repositories + atomic SQL)."""

    def __init__(self, repos: Any, *, namespace: str = "background",
                 engine: Any = None,
                 emit: Callable[[str, Mapping[str, Any]], None] | None =
                 None) -> None:
        self._repos = repos
        self._ns = namespace
        self._engine = engine
        self._emit = emit or (lambda t, p: None)
        self._repo_cache: dict[str, Any] = {}

    # -- setup ------------------------------------------------------------
    def ensure_schemas(self) -> None:
        for schema in SCHEMAS:
            self._repo(schema.name, schema=schema)

    def _repo(self, table: str, *, schema: TableSchema | None = None
              ) -> Any:
        repo = self._repo_cache.get(table)
        if repo is None:
            if schema is None:
                schema = next(s for s in SCHEMAS if s.name == table)
            repo = self._repos.create(schema, namespace=self._ns)
            self._repo_cache[table] = repo
        return repo

    @property
    def engine(self) -> Any:
        if self._engine is None:
            raise BackgroundError(
                "data.database engine unavailable for atomic ops")
        return self._engine

    def _now(self) -> str:
        return utcnow_iso()

    # -- tasks ------------------------------------------------------------
    def task_to_row(self, task: BackgroundTask) -> dict[str, Any]:
        return {
            "task_id": task.task_id,
            "task_type": task.task_type,
            "handler_version": task.handler_version,
            "queue_id": task.queue_id,
            "status": task.status.value,
            "priority": int(task.priority),
            "payload_json": json.dumps(dict(task.payload), sort_keys=True,
                                       default=str),
            "payload_schema_version": task.payload_schema_version,
            "created_at": task.created_at,
            "created_epoch": task.created_epoch,
            "scheduled_at": task.scheduled_at,
            "scheduled_epoch": epoch_of(task.scheduled_at),
            "started_at": task.started_at,
            "completed_at": task.completed_at,
            "heartbeat_at": task.heartbeat_at,
            "timeout_seconds": task.timeout_seconds,
            "retry_policy_json": json.dumps(task.retry_policy.as_dict(),
                                            sort_keys=True),
            "attempt_count": task.attempt_count,
            "max_attempts": task.max_attempts,
            "idempotency_key": task.idempotency_key,
            "correlation_id": task.correlation_id,
            "parent_task_id": task.parent_task_id,
            "workflow_id": task.workflow_id,
            "workflow_node_id": task.workflow_node_id,
            "schedule_id": task.schedule_id,
            "side_effect": task.side_effect.value,
            "execution_metadata_json": json.dumps(
                dict(task.execution_metadata), sort_keys=True,
                default=str),
            "result_ref": task.result_ref,
            "result_summary": task.result_summary,
            "error_category": task.error_category,
            "error_message": task.error_message,
            "cancel_requested": 1 if task.cancel_requested else 0,
            "lease_token": task.lease_token,
            "lease_owner": task.lease_owner,
            "lease_expires_at": task.lease_expires_at,
            "lease_expires_epoch": epoch_of(task.lease_expires_at),
            "execution_generation": task.execution_generation,
            "next_retry_at": task.next_retry_at,
            "next_retry_epoch": epoch_of(task.next_retry_at),
            "version": task.version,
        }

    @classmethod
    def row_to_task(cls, row: Mapping[str, Any]) -> BackgroundTask:
        from .models import RetryPolicy as RP
        from .types import Priority as P, SideEffect as SE
        return BackgroundTask(
            task_id=row["task_id"],
            task_type=row["task_type"],
            handler_version=row["handler_version"],
            queue_id=row["queue_id"],
            status=TaskStatus.coerce(row["status"]),
            priority=P.coerce(row["priority"]),
            payload=json.loads(row.get("payload_json") or "{}"),
            payload_schema_version=row.get("payload_schema_version", "1"),
            created_at=row["created_at"],
            created_epoch=int(row.get("created_epoch") or 0),
            scheduled_at=row.get("scheduled_at"),
            started_at=row.get("started_at"),
            completed_at=row.get("completed_at"),
            heartbeat_at=row.get("heartbeat_at"),
            timeout_seconds=float(row.get("timeout_seconds") or 300.0),
            retry_policy=RP(**json.loads(row.get("retry_policy_json")
                                         or "{}")),
            attempt_count=int(row.get("attempt_count") or 0),
            max_attempts=int(row.get("max_attempts") or 3),
            idempotency_key=row.get("idempotency_key"),
            correlation_id=row.get("correlation_id"),
            parent_task_id=row.get("parent_task_id"),
            workflow_id=row.get("workflow_id"),
            workflow_node_id=row.get("workflow_node_id"),
            schedule_id=row.get("schedule_id"),
            side_effect=SE(row.get("side_effect") or "idempotent"),
            execution_metadata=json.loads(
                row.get("execution_metadata_json") or "{}"),
            result_ref=row.get("result_ref"),
            result_summary=row.get("result_summary"),
            error_category=row.get("error_category"),
            error_message=row.get("error_message"),
            cancel_requested=bool(row.get("cancel_requested")),
            lease_token=row.get("lease_token"),
            lease_owner=row.get("lease_owner"),
            lease_expires_at=row.get("lease_expires_at"),
            execution_generation=int(row.get("execution_generation") or 0),
            next_retry_at=row.get("next_retry_at"),
            version=int(row.get("version") or 1),
        )

    def insert_task(self, task: BackgroundTask) -> BackgroundTask:
        row = self.task_to_row(task)
        repo = self._repo("bg_tasks")
        if task.idempotency_key:
            existing = repo.list(
                filters=[FilterSpec("idempotency_key", value=task.idempotency_key)],
                limit=1)
            if existing:
                return self.row_to_task(existing[0])
        stored = repo.insert(row)
        return self.row_to_task(stored)

    def get_task(self, task_id: str) -> BackgroundTask | None:
        row = self._repo("bg_tasks").get(task_id)
        return self.row_to_task(row) if row else None

    def list_tasks(self, *, status: str | None = None,
                   queue_id: str | None = None,
                   task_type: str | None = None,
                   workflow_id: str | None = None,
                   correlation_id: str | None = None,
                   limit: int = 50, offset: int = 0
                   ) -> list[BackgroundTask]:
        filters: list[FilterSpec] = []
        if status:
            filters.append(FilterSpec("status", value=status))
        if queue_id:
            filters.append(FilterSpec("queue_id", value=queue_id))
        if task_type:
            filters.append(FilterSpec("task_type", value=task_type))
        if workflow_id:
            filters.append(FilterSpec("workflow_id", value=workflow_id))
        if correlation_id:
            filters.append(FilterSpec("correlation_id", value=correlation_id))
        rows = self._repo("bg_tasks").list(
            filters=filters, limit=min(int(limit), MAX_PAGE),
            offset=int(offset))
        return [self.row_to_task(r) for r in rows]

    def count_tasks(self, *, status: str | None = None,
                    queue_id: str | None = None) -> int:
        filters: list[FilterSpec] = []
        if status:
            filters.append(FilterSpec("status", value=status))
        if queue_id:
            filters.append(FilterSpec("queue_id", value=queue_id))
        return self._repo("bg_tasks").count(filters=filters)

    def find_by_idempotency(self, key: str) -> BackgroundTask | None:
        rows = self._repo("bg_tasks").list(
            filters=[FilterSpec("idempotency_key", value=key)], limit=1)
        return self.row_to_task(rows[0]) if rows else None

    # -- atomic transitions ----------------------------------------------
    def _exec(self, sql: str, params: Sequence[Any]) -> int:
        cur = self.engine.execute(sql, list(params))
        return int(cur.rowcount or 0)

    def _query(self, sql: str, params: Sequence[Any]) -> list[dict]:
        return [dict(r) for r in self.engine.query(sql, list(params))]

    def claim_task(self, task_id: str, *, worker_id: str,
                   lease_token: str, lease_seconds: float,
                   per_type_cap: int = 0,
                   per_queue_cap: int = 0
                   ) -> BackgroundTask:
        """Atomically claim a queued task (lease + generation bump).

        ``per_type_cap``/``per_queue_cap`` are enforced INSIDE the
        claim transaction so concurrent workers cannot race past the
        concurrency limits (0 = unlimited).
        """
        now = self._now()
        expires = iso(
            __import__("datetime").datetime.fromtimestamp(
                now_epoch() + int(lease_seconds)).replace(
                tzinfo=__import__("datetime").timezone.utc))
        with self.engine.transaction():
            # capacity guard (atomic with the claim update)
            row = self._query(
                "SELECT task_type, queue_id FROM bg_tasks "
                "WHERE namespace=? AND task_id=?",
                [self._ns, task_id])
            if not row:
                raise StaleLeaseError(
                    f"cannot claim missing task {task_id}",
                    context={"task_id": task_id})
            t_type, q_id = row[0]["task_type"], row[0]["queue_id"]
            if per_type_cap > 0:
                n_active = int(self._query(
                    "SELECT COUNT(*) AS n FROM bg_tasks "
                    "WHERE namespace=? AND task_type=? "
                    "AND status IN ('claimed','running',"
                    "'cancel_requested')",
                    [self._ns, t_type])[0]["n"])
                if n_active >= per_type_cap:
                    raise BackgroundError(
                        f"per-type concurrency {per_type_cap} "
                        "reached",
                        context={"task_type": t_type,
                                 "cap": per_type_cap})
            if per_queue_cap > 0:
                n_q = int(self._query(
                    "SELECT COUNT(*) AS n FROM bg_tasks "
                    "WHERE namespace=? AND queue_id=? "
                    "AND status IN ('claimed','running',"
                    "'cancel_requested')",
                    [self._ns, q_id])[0]["n"])
                if n_q >= per_queue_cap:
                    raise BackgroundError(
                        f"queue concurrency {per_queue_cap} "
                        "reached",
                        context={"queue_id": q_id,
                                 "cap": per_queue_cap})
            n = self._exec(
                "UPDATE bg_tasks SET status=?, lease_token=?, "
                "lease_owner=?, lease_expires_at=?, "
                "lease_expires_epoch=?, "
                "execution_generation=execution_generation+1, "
                "version=version+1, started_at=COALESCE(started_at, ?) "
                "WHERE namespace=? AND task_id=? AND status=?",
                [TaskStatus.CLAIMED.value, lease_token, worker_id,
                 expires, epoch_of(expires), now, self._ns, task_id,
                 TaskStatus.QUEUED.value])
        if n != 1:
            task = self.get_task(task_id)
            raise StaleLeaseError(
                f"cannot claim task {task_id} in status "
                f"{task.status.value if task else 'missing'}",
                context={"task_id": task_id,
                         "status": task.status.value if task else None})
        task = self.get_task(task_id)
        assert task is not None
        self.add_transition(task_id, TaskStatus.QUEUED.value,
                            TaskStatus.CLAIMED.value, actor=worker_id,
                            reason="claimed",
                            generation=task.execution_generation)
        return task

    def transition(self, task_id: str, to_status: TaskStatus | str,
                   *, actor: str = "system", reason: str = "",
                   lease_token: str | None = None,
                   generation: int | None = None,
                   expected: Sequence[TaskStatus | str] | None = None,
                   fields: Mapping[str, Any] | None = None
                   ) -> BackgroundTask:
        """Validated, guarded state transition (fencing-aware).

        ``lease_token``/``generation`` pin the mutation to the current
        owner; a stale worker gets :class:`StaleLeaseError`.
        """
        target = TaskStatus.coerce(to_status)
        row = self._repo("bg_tasks").get(task_id)
        if row is None:
            raise TaskStateError(f"task not found: {task_id}",
                                 context={"task_id": task_id})
        current = TaskStatus.coerce(row["status"])
        # ownership guard FIRST: a stale writer must get a fencing
        # error regardless of the transition it attempts
        if lease_token is not None and \
                (row.get("lease_token") or None) != lease_token:
            raise StaleLeaseError(
                f"stale lease for {task_id}: writer no longer owns "
                "the task",
                context={"task_id": task_id, "from": current.value,
                         "to": target.value})
        if generation is not None and int(
                row.get("execution_generation") or 0) != int(
                generation):
            raise StaleLeaseError(
                f"stale generation for {task_id}",
                context={"task_id": task_id,
                         "current_generation":
                             int(row.get("execution_generation") or 0),
                         "writer_generation": int(generation)})
        check_transition(current, target)     # validates legality

        sets = ["status=?", "version=version+1"]
        params: list[Any] = [target.value]
        if fields:
            for col, val in fields.items():
                sets.append(f"{col}=?")
                params.append(val)
        where = ["namespace=?", "task_id=?", "status=?"]
        wparams: list[Any] = [self._ns, task_id, current.value]
        if expected is not None:
            allowed = [TaskStatus.coerce(s).value for s in expected]
            where.append(f"status IN ({','.join('?' for _ in allowed)})")
            wparams.extend(allowed)
        if lease_token is not None:
            where.append("lease_token=?")
            wparams.append(lease_token)
        if generation is not None:
            where.append("execution_generation=?")
            wparams.append(int(generation))
        sql = (f"UPDATE bg_tasks SET {', '.join(sets)} "
               f"WHERE {' AND '.join(where)}")
        n = self._exec(sql, params + wparams)
        if n != 1:
            fresh = self._repo("bg_tasks").get(task_id)
            raise StaleLeaseError(
                f"transition rejected for {task_id} "
                f"({current.value} → {target.value}) — stale lease "
                "or concurrent modification",
                context={"task_id": task_id,
                         "from": current.value,
                         "to": target.value,
                         "status": (fresh or {}).get("status")})
        self.add_transition(task_id, current.value, target.value,
                            actor=actor, reason=reason,
                            generation=int(
                                (fields or {}).get(
                                    "execution_generation", 0)
                                or generation or 0))
        task = self.get_task(task_id)
        assert task is not None
        return task

    def add_transition(self, task_id: str, from_status: str,
                       to_status: str, *, actor: str = "system",
                       reason: str = "", generation: int = 0) -> None:
        tr = TaskTransition.create(task_id, from_status, to_status,
                                   actor=actor, reason=reason,
                                   generation=generation)
        self._repo("bg_task_transitions").insert({
            "transition_id": tr.transition_id, "task_id": tr.task_id,
            "from_status": tr.from_status, "to_status": tr.to_status,
            "at": tr.at, "actor": tr.actor, "reason": tr.reason,
            "generation": tr.generation, "version": 1})

    def transitions_of(self, task_id: str, *, limit: int = 100
                       ) -> list[dict[str, Any]]:
        return self._repo("bg_task_transitions").list(
            filters=[FilterSpec("task_id", value=task_id)],
            sorts=[SortSpec("at")], limit=min(int(limit), MAX_PAGE))

    def heartbeat(self, task_id: str, *, lease_token: str,
                  lease_seconds: float) -> bool:
        now = self._now()
        expires = iso(
            __import__("datetime").datetime.fromtimestamp(
                now_epoch() + int(lease_seconds)).replace(
                tzinfo=__import__("datetime").timezone.utc))
        n = self._exec(
            "UPDATE bg_tasks SET heartbeat_at=?, lease_expires_at=?, "
            "lease_expires_epoch=?, version=version+1 "
            "WHERE namespace=? AND task_id=? AND lease_token=? "
            "AND status IN (?, ?)",
            [now, expires, epoch_of(expires), self._ns, task_id,
             lease_token, TaskStatus.CLAIMED.value,
             TaskStatus.RUNNING.value])
        return n == 1

    def extend_lease(self, task_id: str, *, lease_token: str,
                     lease_seconds: float) -> bool:
        return self.heartbeat(task_id, lease_token=lease_token,
                              lease_seconds=lease_seconds)

    def request_cancel(self, task_id: str) -> BackgroundTask:
        task = self.get_task(task_id)
        if task is None:
            raise TaskStateError(f"task not found: {task_id}")
        if task.is_terminal:
            return task
        fields = {"cancel_requested": 1}
        if task.status in (TaskStatus.QUEUED, TaskStatus.SCHEDULED,
                           TaskStatus.CREATED):
            # never started → straight to cancelled
            return self.transition(
                task_id, TaskStatus.CANCELLED, actor="api",
                reason="cancelled before execution", fields=fields)
        return self.transition(
            task_id, TaskStatus.CANCEL_REQUESTED, actor="api",
            reason="cancellation requested", expected=[
                task.status], fields=fields)

    # -- attempts / results ------------------------------------------------
    def add_attempt(self, attempt: TaskAttempt) -> None:
        self._repo("bg_task_attempts").insert({
            "attempt_id": attempt.attempt_id,
            "task_id": attempt.task_id,
            "attempt_no": attempt.attempt_no,
            "worker_id": attempt.worker_id,
            "started_at": attempt.started_at,
            "finished_at": attempt.finished_at,
            "outcome": attempt.outcome,
            "error_category": attempt.error_category,
            "error_message": attempt.error_message,
            "duration_ms": attempt.duration_ms,
            "lease_token": attempt.lease_token,
            "execution_generation": attempt.execution_generation,
            "version": 1})

    def finish_attempt(self, attempt_id: str, *, outcome: str,
                       error_category: str | None = None,
                       error_message: str | None = None,
                       duration_ms: int | None = None) -> None:
        self._repo("bg_task_attempts").update(attempt_id, {
            "finished_at": self._now(), "outcome": outcome,
            "error_category": error_category,
            "error_message": (error_message or "")[:1000] or None,
            "duration_ms": duration_ms,
            "version": (lambda r: int(r.get("version", 1)) + 1)(
                self._repo("bg_task_attempts").get(attempt_id) or {})},
            expected_version=int(
                (self._repo("bg_task_attempts").get(attempt_id) or {}
                 ).get("version", 1)))

    def attempts_of(self, task_id: str) -> list[dict[str, Any]]:
        return self._repo("bg_task_attempts").list(
            filters=[FilterSpec("task_id", value=task_id)],
            sorts=[SortSpec("attempt_no")], limit=MAX_PAGE)

    def store_result(self, task_id: str, *, result: Any,
                     inline_limit: int, ref: str | None = None
                     ) -> tuple[str | None, str | None]:
        """Persist result (inline when small) → (ref, summary)."""
        raw = json.dumps(result, sort_keys=True, default=str) \
            if result is not None else ""
        size = len(raw.encode("utf-8"))
        summary = (raw[:200] if raw else None)
        if size <= inline_limit:
            self._repo("bg_results").insert({
                "task_id": task_id, "result_json": raw or None,
                "result_ref": None, "stored_at": self._now(),
                "size_bytes": size, "version": 1})
            return None, summary
        # large results: store reference only (caller supplies ref
        # from data.storage) — never blow up the task row
        self._repo("bg_results").insert({
            "task_id": task_id, "result_json": None,
            "result_ref": ref or f"storage://pending/{task_id}",
            "stored_at": self._now(), "size_bytes": size,
            "version": 1})
        return ref or f"storage://pending/{task_id}", summary

    def get_result(self, task_id: str) -> dict[str, Any] | None:
        row = self._repo("bg_results").get(task_id)
        return dict(row) if row else None

    # -- queues -----------------------------------------------------------
    def upsert_queue(self, row: Mapping[str, Any]) -> dict[str, Any]:
        repo = self._repo("bg_queues")
        existing = repo.get(row["queue_id"])
        if existing is None:
            return repo.insert(dict(row))
        changes = {k: v for k, v in dict(row).items()
                   if k not in ("queue_id", "namespace", "version")}
        changes["version"] = int(existing.get("version", 1)) + 1
        return repo.update(row["queue_id"], changes,
                           expected_version=int(
                               existing.get("version", 1)))

    def get_queue_row(self, queue_id: str) -> dict[str, Any] | None:
        row = self._repo("bg_queues").get(queue_id)
        return dict(row) if row else None

    def list_queue_rows(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._repo("bg_queues").list(
            limit=MAX_PAGE)]

    def queue_depth(self, queue_id: str) -> int:
        return self._repo("bg_tasks").count(filters=[
            FilterSpec("queue_id", value=queue_id),
            FilterSpec("status", value=TaskStatus.QUEUED.value)])

    def queue_depth_by_status(self, queue_id: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for st in TaskStatus:
            out[st.value] = self._repo("bg_tasks").count(filters=[
                FilterSpec("queue_id", value=queue_id),
                FilterSpec("status", value=st.value)])
        return out

    def active_count(self, *, queue_id: str | None = None,
                     task_type: str | None = None) -> int:
        filters = [FilterSpec("status", value=s) for s in ACTIVE_STATUSES]
        if queue_id:
            filters.append(FilterSpec("queue_id", value=queue_id))
        if task_type:
            filters.append(FilterSpec("task_type", value=task_type))
        return self._repo("bg_tasks").count(filters=filters)

    # -- dispatch claim (fair, aged) --------------------------------------
    def pick_next_task(self, *, queue_ids: Sequence[str],
                       global_cap: int, per_type_cap: int,
                       aging_seconds: float, aging_max_boost: int,
                       now_epoch_int: int | None = None
                       ) -> dict[str, Any] | None:
        """Select the next claimable task with observable fairness.

        Effective priority = priority + min(aging_max_boost,
        floor(age / aging_seconds)); ties broken by created_epoch
        (FIFO within equivalent effective priority).  Returns the row
        plus a human-readable ``selection_reason``.
        """
        if not queue_ids:
            return None
        now = now_epoch_int if now_epoch_int is not None else now_epoch()
        placeholders = ",".join("?" for _ in queue_ids)
        rows = self._query(
            f"SELECT * FROM bg_tasks WHERE namespace=? AND status=? "
            f"AND queue_id IN ({placeholders}) "
            f"AND (next_retry_epoch IS NULL OR next_retry_epoch <= ?) "
            f"ORDER BY priority DESC, created_epoch ASC LIMIT 60",
            [self._ns, TaskStatus.QUEUED.value, *queue_ids, now])
        if not rows:
            return None
        best: dict[str, Any] | None = None
        best_score = -1.0
        best_reason = ""
        per_type_running: dict[str, int] = {}
        for row in rows:
            age = max(0, now - int(row.get("created_epoch") or 0))
            boost = 0
            if aging_seconds > 0:
                boost = min(aging_max_boost, int(age / aging_seconds))
            score = int(row["priority"]) + boost   # full levels
            # per-type cap check (count actives lazily)
            t = row["task_type"]
            if t not in per_type_running:
                per_type_running[t] = self.active_count(task_type=t)
            if per_type_running[t] >= per_type_cap:
                continue
            if score > best_score:
                best = row
                best_score = score
                best_reason = (
                    f"priority={row['priority']} aging_boost=+{boost} "
                    f"age={age}s queue={row['queue_id']}")
        if best is None:
            return None
        best["selection_reason"] = best_reason
        return best

    # -- workers ----------------------------------------------------------
    def upsert_worker(self, row: Mapping[str, Any]) -> None:
        repo = self._repo("bg_workers")
        existing = repo.get(row["worker_id"])
        if existing is None:
            repo.insert(dict(row))
        else:
            changes = {k: v for k, v in dict(row).items()
                       if k not in ("worker_id", "namespace")}
            changes["version"] = int(existing.get("version", 1)) + 1
            repo.update(row["worker_id"], changes)

    def list_workers(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._repo("bg_workers").list(
            limit=MAX_PAGE)]

    # -- schedules --------------------------------------------------------
    def upsert_schedule(self, row: Mapping[str, Any]) -> dict[str, Any]:
        repo = self._repo("bg_schedules")
        existing = repo.get(row["schedule_id"])
        if existing is None:
            return repo.insert(dict(row))
        changes = {k: v for k, v in dict(row).items()
                   if k not in ("schedule_id", "namespace")}
        changes["version"] = int(existing.get("version", 1)) + 1
        return repo.update(row["schedule_id"], changes,
                           expected_version=int(existing.get("version", 1)))

    def get_schedule_row(self, schedule_id: str) -> dict[str, Any] | None:
        row = self._repo("bg_schedules").get(schedule_id)
        return dict(row) if row else None

    def list_schedule_rows(self, *, enabled_only: bool = False
                           ) -> list[dict[str, Any]]:
        filters = []
        if enabled_only:
            filters.append(FilterSpec("state", value="enabled"))
        return [dict(r) for r in self._repo("bg_schedules").list(
            filters=filters, limit=MAX_PAGE)]

    def due_schedules(self, now_epoch_int: int) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM bg_schedules WHERE namespace=? "
            "AND state='enabled' AND next_run_epoch IS NOT NULL "
            "AND next_run_epoch <= ? ORDER BY next_run_epoch ASC "
            "LIMIT 100",
            [self._ns, now_epoch_int])
        return rows

    def add_schedule_run(self, row: Mapping[str, Any]) -> None:
        self._repo("bg_schedule_runs").insert(dict(row))

    def update_schedule_run(self, run_id: str,
                            changes: Mapping[str, Any]) -> None:
        repo = self._repo("bg_schedule_runs")
        existing = repo.get(run_id)
        if existing is None:
            return
        ch = dict(changes)
        ch["version"] = int(existing.get("version", 1)) + 1
        repo.update(run_id, ch, expected_version=int(
            existing.get("version", 1)))

    def schedule_runs(self, schedule_id: str, *, limit: int = 50
                      ) -> list[dict[str, Any]]:
        return [dict(r) for r in self._repo("bg_schedule_runs").list(
            filters=[FilterSpec("schedule_id", value=schedule_id)],
            sorts=[SortSpec("planned_epoch", descending=True)],
            limit=min(int(limit), MAX_PAGE))]

    def active_schedule_runs(self, schedule_id: str) -> int:
        return self._repo("bg_schedule_runs").count(filters=[
            FilterSpec("schedule_id", value=schedule_id),
            FilterSpec("status", value="enqueued")])

    # -- workflows --------------------------------------------------------
    def upsert_workflow(self, row: Mapping[str, Any]) -> dict[str, Any]:
        repo = self._repo("bg_workflows")
        existing = repo.get(row["workflow_id"])
        if existing is None:
            return repo.insert(dict(row))
        changes = {k: v for k, v in dict(row).items()
                   if k not in ("workflow_id", "namespace")}
        changes["version"] = int(existing.get("version", 1)) + 1
        return repo.update(row["workflow_id"], changes,
                           expected_version=int(
                               existing.get("version", 1)))

    def get_workflow_row(self, workflow_id: str) -> dict[str, Any] | None:
        row = self._repo("bg_workflows").get(workflow_id)
        return dict(row) if row else None

    def list_workflow_rows(self, *, status: str | None = None,
                           limit: int = 50) -> list[dict[str, Any]]:
        filters = [FilterSpec("status", value=status)] if status else []
        return [dict(r) for r in self._repo("bg_workflows").list(
            filters=filters, limit=min(int(limit), MAX_PAGE))]

    def insert_node(self, row: Mapping[str, Any]) -> None:
        self._repo("bg_workflow_nodes").insert(dict(row))

    def update_node(self, node_id: str, changes: Mapping[str, Any]
                    ) -> dict[str, Any]:
        repo = self._repo("bg_workflow_nodes")
        existing = repo.get(node_id)
        if existing is None:
            raise TaskStateError(f"node not found: {node_id}")
        ch = dict(changes)
        ch["updated_at"] = self._now()
        ch["version"] = int(existing.get("version", 1)) + 1
        return dict(repo.update(node_id, ch, expected_version=int(
            existing.get("version", 1))))

    def nodes_of(self, workflow_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self._repo("bg_workflow_nodes").list(
            filters=[FilterSpec("workflow_id", value=workflow_id)],
            limit=MAX_PAGE)]

    def node_by_task(self, task_id: str) -> dict[str, Any] | None:
        rows = self._repo("bg_workflow_nodes").list(
            filters=[FilterSpec("task_id", value=task_id)], limit=1)
        return dict(rows[0]) if rows else None

    # -- outbox -----------------------------------------------------------
    def enqueue_outbox(self, record: Mapping[str, Any]) -> None:
        self._repo("bg_outbox").insert(dict(record))

    def due_outbox(self, now_epoch_int: int, *, limit: int
                   ) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM bg_outbox WHERE namespace=? "
            "AND status IN ('pending','failed') "
            "AND (next_attempt_epoch IS NULL OR next_attempt_epoch <= ?) "
            "ORDER BY created_at ASC LIMIT ?",
            [self._ns, now_epoch_int, int(limit)])
        return rows

    def update_outbox(self, outbox_id: str, changes: Mapping[str, Any]
                      ) -> None:
        repo = self._repo("bg_outbox")
        existing = repo.get(outbox_id)
        if existing is None:
            return
        ch = dict(changes)
        ch["version"] = int(existing.get("version", 1)) + 1
        repo.update(outbox_id, ch, expected_version=int(
            existing.get("version", 1)))

    def get_outbox(self, outbox_id: str) -> dict[str, Any] | None:
        row = self._repo("bg_outbox").get(outbox_id)
        return dict(row) if row else None

    def list_outbox(self, *, status: str | None = None,
                    limit: int = 50) -> list[dict[str, Any]]:
        filters = [FilterSpec("status", value=status)] if status else []
        return [dict(r) for r in self._repo("bg_outbox").list(
            filters=filters, sorts=[SortSpec("created_at", descending=True)],
            limit=min(int(limit), MAX_PAGE))]

    def add_outbox_attempt(self, outbox_id: str, attempt_no: int,
                           outcome: str, error: str | None) -> None:
        from .models import new_id
        self._repo("bg_outbox_attempts").insert({
            "attempt_row_id": new_id("oba"), "outbox_id": outbox_id,
            "attempt_no": attempt_no, "at": self._now(),
            "outcome": outcome,
            "error": (error or "")[:500] or None, "version": 1})

    def outbox_attempts(self, outbox_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self._repo("bg_outbox_attempts").list(
            filters=[FilterSpec("outbox_id", value=outbox_id)],
            sorts=[SortSpec("attempt_no")], limit=MAX_PAGE)]

    # -- dead letters / routes / audit ------------------------------------
    def add_dead_letter(self, row: Mapping[str, Any]) -> None:
        self._repo("bg_dead_letters").insert(dict(row))

    def list_dead_letters(self, *, object_type: str | None = None,
                          limit: int = 50) -> list[dict[str, Any]]:
        filters = ([FilterSpec("object_type", value=object_type)]
                   if object_type else [])
        return [dict(r) for r in self._repo("bg_dead_letters").list(
            filters=filters, sorts=[SortSpec("created_at", descending=True)],
            limit=min(int(limit), MAX_PAGE))]

    def upsert_route(self, row: Mapping[str, Any]) -> dict[str, Any]:
        repo = self._repo("bg_routes")
        existing = repo.get(row["route_id"])
        if existing is None:
            return repo.insert(dict(row))
        changes = {k: v for k, v in dict(row).items()
                   if k not in ("route_id", "namespace", "version")}
        changes["version"] = int(existing.get("version", 1)) + 1
        return repo.update(row["route_id"], changes)

    def list_routes(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._repo("bg_routes").list(
            limit=MAX_PAGE)]

    def remove_route(self, route_id: str) -> bool:
        return bool(self._repo("bg_routes").delete(route_id,
                                                   force=True))

    def add_audit(self, action: str, *, object_type: str = "",
                  object_id: str = "", actor: str = "system",
                  detail: Mapping[str, Any] | None = None) -> None:
        from .models import new_id
        self._repo("bg_audit").insert({
            "audit_id": new_id("aud"), "action": action,
            "object_type": object_type or None,
            "object_id": object_id or None, "actor": actor,
            "detail_json": json.dumps(dict(detail or {}),
                                      sort_keys=True, default=str),
            "at": self._now(), "version": 1})

    def list_audit(self, *, action: str | None = None,
                   object_id: str | None = None,
                   limit: int = 50) -> list[dict[str, Any]]:
        filters: list[FilterSpec] = []
        if action:
            filters.append(FilterSpec("action", value=action))
        if object_id:
            filters.append(FilterSpec("object_id", value=object_id))
        return [dict(r) for r in self._repo("bg_audit").list(
            filters=filters, sorts=[SortSpec("at", descending=True)],
            limit=min(int(limit), MAX_PAGE))]

    # -- recovery helpers -------------------------------------------------
    def expired_active_tasks(self, now_epoch_int: int) -> list[dict]:
        return self._query(
            "SELECT * FROM bg_tasks WHERE namespace=? "
            "AND status IN (?, ?) "
            "AND (lease_expires_epoch IS NULL "
            "OR lease_expires_epoch <= ?) LIMIT 200",
            [self._ns, TaskStatus.CLAIMED.value,
             TaskStatus.RUNNING.value, now_epoch_int])

    def due_retry_wait(self, now_epoch_int: int) -> list[dict]:
        return self._query(
            "SELECT * FROM bg_tasks WHERE namespace=? "
            "AND status=? AND next_retry_epoch IS NOT NULL "
            "AND next_retry_epoch <= ? LIMIT 200",
            [self._ns, TaskStatus.RETRY_WAIT.value, now_epoch_int])

    def interrupted_tasks(self) -> list[dict]:
        return self._query(
            "SELECT * FROM bg_tasks WHERE namespace=? "
            "AND status IN (?, ?) LIMIT 200",
            [self._ns, TaskStatus.INTERRUPTED.value,
             TaskStatus.RECOVERY_PENDING.value])

    def counts_by_status(self) -> dict[str, int]:
        rows = self._query(
            "SELECT status, COUNT(*) AS n FROM bg_tasks "
            "WHERE namespace=? GROUP BY status", [self._ns])
        return {r["status"]: int(r["n"]) for r in rows}

    def integrity_problems(self) -> list[str]:
        problems: list[str] = []
        # running tasks must have a lease
        rows = self._query(
            "SELECT task_id FROM bg_tasks WHERE namespace=? "
            "AND status IN (?, ?) AND lease_token IS NULL LIMIT 50",
            [self._ns, TaskStatus.CLAIMED.value,
             TaskStatus.RUNNING.value])
        for r in rows:
            problems.append(f"active_without_lease:{r['task_id']}")
        # attempts must reference existing tasks
        rows = self._query(
            "SELECT a.task_id FROM bg_task_attempts a "
            "WHERE a.namespace=? AND NOT EXISTS ("
            "  SELECT 1 FROM bg_tasks t WHERE t.task_id=a.task_id "
            "  AND t.namespace=a.namespace) LIMIT 50", [self._ns])
        for r in rows:
            problems.append(f"orphan_attempt:{r['task_id']}")
        return problems
