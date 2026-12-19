"""WorkflowEngine — durable DAG execution with bounded fan-out.

Steps: validate (cycles, depth, fan-out) → persist nodes/edges →
enqueue ready steps → advance on terminal task events → finish.
Recovery re-derives state from persisted node statuses; completed
steps are never re-run.
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Mapping, Sequence

from .errors import (
    WorkflowCycleError,
    WorkflowError,
    WorkflowLimitError,
    WorkflowNotFoundError,
)
from .models import (
    BackgroundTask,
    epoch_of,
    new_id,
    utcnow_iso,
)
from .store import BackgroundStore
from .types import (
    FailurePolicy,
    NodeStatus,
    TaskStatus,
    WorkflowStatus,
)


def _json_dumps(value: Any) -> str:
    import json
    return json.dumps(value, sort_keys=True, default=str)


def _json_loads(raw: Any, default: Any) -> Any:
    import json
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def detect_cycle(nodes: Sequence[Mapping[str, Any]]) -> list[str]:
    """Return a cycle path (node_keys) or [] — iterative DFS."""
    graph: dict[str, list[str]] = {}
    for n in nodes:
        graph[n["node_key"]] = list(n.get("depends_on") or [])
    WHITE, GREY, BLACK = 0, 1, 2
    color = {k: WHITE for k in graph}
    for start in graph:
        if color[start] != WHITE:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        path: list[str] = []
        while stack:
            node, idx = stack[-1]
            if idx == 0:
                color[node] = GREY
                path.append(node)
            deps = graph.get(node, [])
            if idx >= len(deps):
                color[node] = BLACK
                path.pop()
                stack.pop()
                continue
            stack[-1] = (node, idx + 1)
            dep = deps[idx]
            if dep not in graph:
                continue
            if color[dep] == GREY:
                cyc = path[path.index(dep):] + [dep]
                return cyc
            if color[dep] == WHITE:
                stack.append((dep, 0))
    return []


def topological_depth(nodes: Sequence[Mapping[str, Any]]) -> int:
    """Longest dependency chain (0 if empty/cyclic-guarded)."""
    by_key = {n["node_key"]: n for n in nodes}
    memo: dict[str, int] = {}

    def depth(key: str, seen: frozenset[str]) -> int:
        if key in memo:
            return memo[key]
        if key in seen:
            return 0
        n = by_key.get(key)
        if n is None:
            return 0
        deps = list(n.get("depends_on") or [])
        d = 1 + max((depth(dk, seen | {key}) for dk in deps),
                    default=0)
        memo[key] = d
        return d

    return max((depth(k, frozenset()) for k in by_key), default=0)


class WorkflowEngine:
    def __init__(
        self,
        store: BackgroundStore,
        *,
        enqueue: Callable[..., Any],
        max_nodes: int = 200,
        max_depth: int = 20,
        max_fan_out: int = 50,
        emit: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> None:
        self._store = store
        self._enqueue = enqueue
        self._max_nodes = int(max_nodes)
        self._max_depth = int(max_depth)
        self._max_fan_out = int(max_fan_out)
        self._emit = emit or (lambda t, p: None)
        self._advanced = 0
        self._lock = threading.RLock()

    # -- definition & start ------------------------------------------------
    def start(
        self,
        workflow_type: str,
        nodes: Sequence[Mapping[str, Any]],
        *,
        input: Mapping[str, Any] | None = None,   # noqa: A002
        failure_policy: FailurePolicy | str =
        FailurePolicy.STOP_ON_FAILURE,
        workflow_id: str | None = None,
        version: str = "1",
        deadline_at: str | None = None,
        default_queue: str = "default",
        default_priority: int = 2,
    ) -> dict[str, Any]:
        if not nodes:
            raise WorkflowError("workflow needs at least one node")
        if len(nodes) > self._max_nodes:
            raise WorkflowLimitError(
                f"workflow has {len(nodes)} nodes > limit "
                f"{self._max_nodes}")
        seen_keys: set[str] = set()
        norm: list[dict[str, Any]] = []
        for i, n in enumerate(nodes):
            if not isinstance(n, Mapping):
                raise WorkflowError("node must be an object",
                                    context={"index": i})
            key = str(n.get("node_key") or n.get("key")
                      or f"step{i}")
            if key in seen_keys:
                raise WorkflowError(f"duplicate node_key {key!r}")
            seen_keys.add(key)
            task_type = n.get("task_type")
            if not task_type:
                raise WorkflowError(f"node {key!r} missing task_type")
            deps = tuple(str(d) for d in (n.get("depends_on") or []))
            for d in deps:
                if d not in seen_keys and d not in {
                        str(x.get("node_key") or x.get("key")
                            or f"step{j}")
                        for j, x in enumerate(nodes)}:
                    raise WorkflowError(
                        f"node {key!r} depends on unknown {d!r}")
            norm.append({
                "node_key": key, "task_type": str(task_type),
                "payload": dict(n.get("payload") or {}),
                "condition": (dict(n["condition"])
                              if n.get("condition") else None),
                "depends_on": deps,
                "fan_out_field": n.get("fan_out_field"),
                "max_fan_out": int(n.get("max_fan_out")
                                   or self._max_fan_out),
                "compensation_type": n.get("compensation_type"),
                "queue_id": str(n.get("queue_id") or default_queue),
                "priority": int(n.get("priority", default_priority)),
            })
        # deps referencing future keys → check after full set known
        all_keys = {n["node_key"] for n in norm}
        for n in norm:
            for d in n["depends_on"]:
                if d not in all_keys:
                    raise WorkflowError(
                        f"node {n['node_key']!r} depends on unknown "
                        f"{d!r}")
        cycle = detect_cycle(norm)
        if cycle:
            raise WorkflowCycleError(
                "workflow contains a dependency cycle",
                context={"cycle": cycle})
        depth = topological_depth(norm)
        if depth > self._max_depth:
            raise WorkflowLimitError(
                f"workflow depth {depth} exceeds limit "
                f"{self._max_depth}")
        for n in norm:
            if n["max_fan_out"] > self._max_fan_out:
                raise WorkflowLimitError(
                    f"fan-out {n['max_fan_out']} exceeds limit "
                    f"{self._max_fan_out}",
                    context={"node": n["node_key"]})

        policy = (failure_policy if isinstance(failure_policy,
                                               FailurePolicy)
                  else FailurePolicy(str(failure_policy)))
        wf_id = workflow_id or new_id("wfx")
        if self._store.get_workflow_row(wf_id) is not None:
            raise WorkflowError(f"workflow id exists: {wf_id}")
        now = utcnow_iso()
        self._store.upsert_workflow({
            "workflow_id": wf_id, "workflow_type": workflow_type,
            "wf_version": version,
            "status": WorkflowStatus.RUNNING.value,
            "input_json": _json_dumps(dict(input or {})),
            "failure_policy": policy.value, "created_at": now,
            "started_at": now, "completed_at": None,
            "output_json": None, "error_message": None,
            "deadline_at": deadline_at, "cancel_requested": 0,
            "recovery_count": 0, "version": 1})
        for n in norm:
            self._store.insert_node({
                "node_id": new_id("nd"), "workflow_id": wf_id,
                "node_key": n["node_key"],
                "task_type": n["task_type"],
                "status": NodeStatus.PENDING.value,
                "payload_json": _json_dumps(n["payload"]),
                "condition_json": (_json_dumps(n["condition"])
                                   if n["condition"] else None),
                "depends_on_json": _json_dumps(list(n["depends_on"])),
                "task_id": None, "result_json": None,
                "fan_out_field": n["fan_out_field"],
                "max_fan_out": n["max_fan_out"],
                "compensation_type": n["compensation_type"],
                "attempts": 0, "updated_at": now, "version": 1,
                "queue_id": n["queue_id"],
                "priority": n["priority"]})
        # stash routing hints inside payload metadata for enqueue
        self._emit("background.workflow_started", {
            "schema": "background.v1", "workflow_id": wf_id,
            "workflow_type": workflow_type,
            "nodes": len(norm), "depth": depth})
        self.advance(wf_id)
        return self.get(wf_id)

    def get(self, workflow_id: str) -> dict[str, Any]:
        row = self._store.get_workflow_row(workflow_id)
        if row is None:
            raise WorkflowNotFoundError(
                f"workflow not found: {workflow_id}")
        nodes = self._store.nodes_of(workflow_id)
        return {
            "workflow_id": workflow_id,
            "workflow_type": row["workflow_type"],
            "status": row["status"],
            "failure_policy": row["failure_policy"],
            "input": _json_loads(row.get("input_json"), {}),
            "output": _json_loads(row.get("output_json"), None),
            "error": row.get("error_message"),
            "started_at": row.get("started_at"),
            "completed_at": row.get("completed_at"),
            "nodes": [self._node_out(n) for n in nodes],
        }

    @staticmethod
    def _node_out(n: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "node_id": n["node_id"], "node_key": n["node_key"],
            "task_type": n["task_type"], "status": n["status"],
            "task_id": n.get("task_id"),
            "depends_on": _json_loads(n.get("depends_on_json"), []),
            "result": _json_loads(n.get("result_json"), None),
            "attempts": int(n.get("attempts") or 0),
        }

    # -- advancing ---------------------------------------------------------
    def advance(self, workflow_id: str) -> dict[str, Any] | None:
        """Emit newly-ready steps; enforce failure policy."""
        with self._lock:
            return self._advance_locked(workflow_id)

    def _advance_locked(self, workflow_id: str) -> dict[str, Any] | None:
        row = self._store.get_workflow_row(workflow_id)
        if row is None:
            raise WorkflowNotFoundError(
                f"workflow not found: {workflow_id}")
        if row["status"] in (WorkflowStatus.SUCCEEDED.value,
                             WorkflowStatus.FAILED.value,
                             WorkflowStatus.CANCELLED.value,
                             WorkflowStatus.BLOCKED.value):
            return self.get(workflow_id)
        nodes = self._store.nodes_of(workflow_id)
        # self-heal: nodes still marked RUNNING whose task already
        # reached a terminal state (missed/failed terminal hook)
        for n in nodes:
            if n["status"] == NodeStatus.RUNNING.value and \
                    n.get("task_id"):
                task = self._store.get_task(n["task_id"])
                if task is not None and task.is_terminal:
                    nodes = [x for x in nodes]
                    self._apply_terminal_to_node(task, n)
        nodes = self._store.nodes_of(workflow_id)
        by_key = {n["node_key"]: n for n in nodes}
        started: list[str] = []

        # failure gate first
        failed = [n for n in nodes
                  if n["status"] == NodeStatus.FAILED.value]
        policy = FailurePolicy(row["failure_policy"])
        if failed and policy is FailurePolicy.STOP_ON_FAILURE:
            return self._block(workflow_id, nodes,
                               reason="stop_on_failure")
        if failed and policy is FailurePolicy.MANUAL_INTERVENTION:
            return self._block(workflow_id, nodes,
                               reason="manual_intervention")
        if failed and policy is FailurePolicy.COMPENSATION_REQUIRED:
            return self._compensate(workflow_id, nodes, policy)
        if failed and policy is FailurePolicy.RETRY_FAILED_STEP:
            for n in failed:
                self._retry_node(workflow_id, n)
            # re-fetch: retried nodes are PENDING again and must be
            # relaunched in this same pass
            nodes = self._store.nodes_of(workflow_id)
            by_key = {n["node_key"]: n for n in nodes}
        # independent branches continue regardless
        wf_input = _json_loads(row.get("input_json"), {})

        for n in nodes:
            if n["status"] not in (NodeStatus.PENDING.value,
                                   NodeStatus.READY.value,
                                   NodeStatus.WAITING_FAN_IN.value):
                continue
            deps = _json_loads(n.get("depends_on_json"), [])
            dep_rows = [by_key[d] for d in deps if d in by_key]
            # wait for dependencies to finish BEFORE any condition
            # evaluation (results do not exist while deps still run)
            if any(d["status"] in (NodeStatus.PENDING.value,
                                   NodeStatus.READY.value,
                                   NodeStatus.RUNNING.value,
                                   NodeStatus.WAITING_FAN_IN.value)
                   for d in dep_rows):
                # wait — but count completed deps for fan-in display
                if any(d["status"] == NodeStatus.SUCCEEDED.value
                       for d in dep_rows) and len(dep_rows) > 1:
                    self._store.update_node(n["node_id"], {
                        "status": NodeStatus.WAITING_FAN_IN.value})
                continue
            if any(d["status"] == NodeStatus.FAILED.value
                   for d in dep_rows):
                if policy in (FailurePolicy.STOP_ON_FAILURE,
                              FailurePolicy.MANUAL_INTERVENTION,
                              FailurePolicy.COMPENSATION_REQUIRED):
                    continue   # blocked upstream
                # CONTINUE_INDEPENDENT / RETRY_FAILED_STEP: skip node
                self._store.update_node(n["node_id"], {
                    "status": NodeStatus.SKIPPED.value,
                    "result_json": _json_dumps(
                        {"skipped": "upstream_failed"})})
                continue
            if any(d["status"] == NodeStatus.SKIPPED.value
                   for d in dep_rows):
                self._store.update_node(n["node_id"], {
                    "status": NodeStatus.SKIPPED.value,
                    "result_json": _json_dumps(
                        {"skipped": "upstream_skipped"})})
                continue
            # all deps terminal → evaluate the condition now
            if n.get("condition_json"):
                cond = _json_loads(n["condition_json"], {})
                if not self._evaluate(cond, dep_rows, wf_input):
                    self._store.update_node(n["node_id"], {
                        "status": NodeStatus.SKIPPED.value})
                    continue
            # ready → enqueue
            started.extend(self._launch(workflow_id, n, wf_input,
                                        by_key))

        self._emit("background.workflow_advanced", {
            "schema": "background.v1", "workflow_id": workflow_id,
            "launched": len(started)})
        if started:
            self._advanced += len(started)
        # completion check
        nodes = self._store.nodes_of(workflow_id)
        self._maybe_finish(workflow_id, nodes, policy)
        return self.get(workflow_id)

    def _launch(self, workflow_id: str, n: Mapping[str, Any],
                wf_input: Mapping[str, Any],
                by_key: Mapping[str, Mapping[str, Any]]
                ) -> list[str]:
        deps = _json_loads(n.get("depends_on_json"), [])
        dep_results = {
            d: _json_loads(by_key[d].get("result_json"), None)
            for d in deps if d in by_key}
        payload = _json_loads(n.get("payload_json"), {})
        # inject input/dependency results (bounded)
        merged = dict(payload)
        if "input" not in merged:
            merged["input"] = dict(wf_input)
        if dep_results:
            merged.setdefault("depends", dep_results)
        # fan-out: expand list payloads into bounded parallel tasks
        fan_field = n.get("fan_out_field")
        launched: list[str] = []
        items: list[Any] = []
        if fan_field:
            src = merged
            for part in str(fan_field).split("."):
                src = src.get(part) if isinstance(src, Mapping) else None
                if src is None:
                    break
            if isinstance(src, (list, tuple)):
                items = list(src)
        max_fan = int(n.get("max_fan_out") or self._max_fan_out)
        if items and len(items) > max_fan:
            raise WorkflowLimitError(
                f"fan-out {len(items)} exceeds limit {max_fan}",
                context={"node": n["node_key"]})
        attempts = int(n.get("attempts") or 0)
        if items:
            # parent marker node keeps fan-out tracked
            self._store.update_node(n["node_id"], {
                "status": NodeStatus.RUNNING.value,
                "attempts": attempts + 1})
            parent_type = n["task_type"]
            for i, item in enumerate(items):
                res = self._enqueue(
                    parent_type,
                    {**merged, "fan_out_item": item},
                    queue_id=self._node_queue(n, by_key),
                    workflow_id=workflow_id,
                    workflow_node_id=n["node_id"],
                    execution_metadata={
                        "fan_out_parent": n["node_id"],
                        "fan_out_index": i,
                        "fan_out_key": n["node_key"]},
                    idempotency_key=(
                        f"wf:{workflow_id}:{n['node_key']}"
                        f":a{attempts}:{i}"))
                if res.admitted and res.task_id:
                    launched.append(res.task_id)
            return launched
        self._store.update_node(n["node_id"], {
            "status": NodeStatus.RUNNING.value,
            "attempts": attempts + 1})
        res = self._enqueue(
            n["task_type"], merged,
            queue_id=self._node_queue(n, by_key),
            priority=int(n.get("priority") or 2),
            workflow_id=workflow_id, workflow_node_id=n["node_id"],
            idempotency_key=(f"wf:{workflow_id}:{n['node_key']}"
                             f":a{attempts}"))
        if res.admitted and res.task_id:
            existing = self._store.get_task(res.task_id)
            if res.duplicate and existing is not None and \
                    existing.is_terminal and \
                    existing.status is not TaskStatus.SUCCEEDED:
                # previous attempt ended badly — bump attempts and
                # relaunch under a fresh idempotency key
                self._store.update_node(n["node_id"], {
                    "attempts": attempts + 1})
                res = self._enqueue(
                    n["task_type"], merged,
                    queue_id=self._node_queue(n, by_key),
                    priority=int(n.get("priority") or 2),
                    workflow_id=workflow_id,
                    workflow_node_id=n["node_id"],
                    idempotency_key=(
                        f"wf:{workflow_id}:{n['node_key']}"
                        f":a{attempts + 1}"))
                if res.admitted and res.task_id:
                    self._store.update_node(n["node_id"], {
                        "task_id": res.task_id})
                    launched.append(res.task_id)
                return launched
            self._store.update_node(n["node_id"], {
                "task_id": res.task_id})
            launched.append(res.task_id)
        elif not res.admitted:
            # backpressure — keep node READY for retry on next advance
            self._store.update_node(n["node_id"], {
                "status": NodeStatus.READY.value})
        return launched

    @staticmethod
    def _node_queue(n: Mapping[str, Any],
                    by_key: Mapping[str, Mapping[str, Any]]) -> str:
        return str(n.get("queue_id") or "default")

    def _retry_node(self, workflow_id: str,
                    n: Mapping[str, Any]) -> list[str]:
        # re-queue the step; _launch bumps attempts on the duplicate
        # terminal task and relaunches under a fresh idempotency key
        self._store.update_node(n["node_id"], {
            "status": NodeStatus.PENDING.value,
            "task_id": None})
        return []

    # -- terminal task hook ------------------------------------------------
    def on_task_terminal(self, task: BackgroundTask) -> None:
        """Advance the owning workflow when a step finishes."""
        if not task.workflow_id or not task.workflow_node_id:
            return
        node = None
        for n in self._store.nodes_of(task.workflow_id):
            if n["node_id"] == task.workflow_node_id:
                node = n
                break
        if node is None:
            return
        # fan-out children share the parent node id
        with self._lock:
            self._apply_terminal_to_node(task, node)
        self.advance(task.workflow_id)

    def _apply_terminal_to_node(self, task: BackgroundTask,
                                node: Mapping[str, Any]) -> None:
        """Persist the terminal outcome onto the node (parsed
        result for conditions), then leave advancing to caller."""
        is_fan_out_child = bool(
            (task.execution_metadata or {}).get("fan_out_parent"))
        if task.status is TaskStatus.SUCCEEDED and is_fan_out_child:
            self._on_fan_out_child(task, node)
            return
        if task.status is TaskStatus.SUCCEEDED:
            parsed: Any = None
            row = self._store.get_result(task.task_id)
            raw = (row or {}).get("result_json")
            if raw:
                try:
                    import json as _j
                    parsed = _j.loads(raw)
                except (TypeError, ValueError):
                    parsed = None
            # expose the handler's own dict output for conditions
            # (path "depends.<key>.<field>"); fall back to a summary
            result = (parsed if isinstance(parsed, dict) else
                      {"task_id": task.task_id,
                       "summary": task.result_summary})
            if node["status"] == NodeStatus.RUNNING.value:
                self._store.update_node(node["node_id"], {
                    "status": NodeStatus.SUCCEEDED.value,
                    "result_json": _json_dumps(result),
                    "task_id": task.task_id})
        elif task.status in (TaskStatus.FAILED,
                             TaskStatus.DEAD_LETTERED):
            self._store.update_node(node["node_id"], {
                "status": NodeStatus.FAILED.value,
                "task_id": task.task_id,
                "result_json": _json_dumps({
                    "error": task.error_message,
                    "category": task.error_category})})
        elif task.status in (TaskStatus.CANCELLED,
                             TaskStatus.TIMED_OUT):
            # timeout → failure path (retry policies live on the task)
            st = (NodeStatus.FAILED.value if task.status
                  is TaskStatus.TIMED_OUT
                  else NodeStatus.CANCELLED.value)
            self._store.update_node(node["node_id"], {
                "status": st, "task_id": task.task_id,
                "result_json": _json_dumps({
                    "status": task.status.value})})

    def _on_fan_out_child(self, task: BackgroundTask,
                          node: Mapping[str, Any]) -> None:
        """Aggregate fan-out children into the parent node."""
        import json
        # count fan-out children by querying tasks of this workflow
        siblings = self._store.list_tasks(
            workflow_id=task.workflow_id, limit=500)
        children = [t for t in siblings
                    if t.workflow_node_id == node["node_id"]
                    and (t.execution_metadata or {}).get(
                        "fan_out_parent")]
        if not children:
            return
        if any(t.status is not TaskStatus.SUCCEEDED
               for t in children):
            return    # some siblings still pending/running/retrying
        results = [{"task_id": t.task_id,
                    "index": t.execution_metadata.get(
                        "fan_out_index"),
                    "summary": t.result_summary}
                   for t in sorted(
                       children,
                       key=lambda t: int(t.execution_metadata.get(
                           "fan_out_index") or 0))]
        self._store.update_node(node["node_id"], {
            "status": NodeStatus.SUCCEEDED.value,
            "result_json": _json_dumps({"fan_out": results}),
            "task_id": None})

    # -- finish / block / compensate --------------------------------------
    def _maybe_finish(self, workflow_id: str,
                      nodes: list[Mapping[str, Any]],
                      policy: FailurePolicy) -> None:
        row = self._store.get_workflow_row(workflow_id)
        if row is None or row["status"] in (
                WorkflowStatus.SUCCEEDED.value,
                WorkflowStatus.FAILED.value,
                WorkflowStatus.CANCELLED.value,
                WorkflowStatus.BLOCKED.value):
            return
        statuses = [n["status"] for n in nodes]
        if all(s in (NodeStatus.SUCCEEDED.value, NodeStatus.SKIPPED.value)
               for s in statuses):
            outputs = {
                n["node_key"]: _json_loads(n.get("result_json"), None)
                for n in nodes}
            self._store.upsert_workflow({
                **{k: v for k, v in row.items()
                   if k not in ("namespace", "version")},
                "status": WorkflowStatus.SUCCEEDED.value,
                "completed_at": utcnow_iso(),
                "output_json": _json_dumps(outputs),
                "version": int(row.get("version", 1)) + 1})
            self._emit("background.workflow_succeeded", {
                "schema": "background.v1",
                "workflow_id": workflow_id})
            return
        if any(s == NodeStatus.FAILED.value for s in statuses) and \
                policy in (FailurePolicy.STOP_ON_FAILURE,
                           FailurePolicy.MANUAL_INTERVENTION):
            return  # blocked already handled
        # dead-end detection: nothing running/ready but not finished
        stuck = all(s in (NodeStatus.SUCCEEDED.value,
                          NodeStatus.SKIPPED.value,
                          NodeStatus.FAILED.value,
                          NodeStatus.CANCELLED.value,
                          NodeStatus.PENDING.value)
                    for s in statuses)
        running_or_ready = any(
            s in (NodeStatus.RUNNING.value, NodeStatus.READY.value,
                  NodeStatus.WAITING_FAN_IN.value)
            for s in statuses)
        pending_only = any(s == NodeStatus.PENDING.value
                           for s in statuses)
        if stuck and not running_or_ready:
            if any(s in (NodeStatus.FAILED.value,
                         NodeStatus.CANCELLED.value)
                   for s in statuses):
                self._store.upsert_workflow({
                    **{k: v for k, v in row.items()
                       if k not in ("namespace", "version")},
                    "status": WorkflowStatus.FAILED.value,
                    "completed_at": utcnow_iso(),
                    "error_message": "one or more steps failed",
                    "version": int(row.get("version", 1)) + 1})
                self._emit("background.workflow_failed", {
                    "schema": "background.v1",
                    "workflow_id": workflow_id,
                    "reason": "step_failure"})
            elif pending_only:
                self._store.upsert_workflow({
                    **{k: v for k, v in row.items()
                       if k not in ("namespace", "version")},
                    "status": WorkflowStatus.FAILED.value,
                    "completed_at": utcnow_iso(),
                    "error_message": "no runnable steps remain",
                    "version": int(row.get("version", 1)) + 1})
                self._emit("background.workflow_failed", {
                    "schema": "background.v1",
                    "workflow_id": workflow_id,
                    "reason": "deadlock_guard"})

    def _block(self, workflow_id: str,
               nodes: list[Mapping[str, Any]],
               *, reason: str) -> dict[str, Any]:
        row = self._store.get_workflow_row(workflow_id)
        assert row is not None
        if row["status"] != WorkflowStatus.BLOCKED.value:
            self._store.upsert_workflow({
                **{k: v for k, v in row.items()
                   if k not in ("namespace", "version")},
                "status": WorkflowStatus.BLOCKED.value,
                "completed_at": utcnow_iso(),
                "error_message": f"blocked: {reason}",
                "version": int(row.get("version", 1)) + 1})
            self._emit("background.workflow_blocked", {
                "schema": "background.v1",
                "workflow_id": workflow_id, "reason": reason})
        return self.get(workflow_id)

    def _compensate(self, workflow_id: str,
                    nodes: list[Mapping[str, Any]],
                    policy: FailurePolicy) -> dict[str, Any]:
        """COMPENSATION_REQUIRED: enqueue compensation for finished
        steps (reverse topological), then block the workflow."""
        row = self._store.get_workflow_row(workflow_id)
        assert row is not None
        done = [n for n in nodes
                if n["status"] == NodeStatus.SUCCEEDED.value
                and n.get("compensation_type")]
        self._store.upsert_workflow({
            **{k: v for k, v in row.items()
               if k not in ("namespace", "version")},
            "status": WorkflowStatus.COMPENSATING.value,
            "version": int(row.get("version", 1)) + 1})
        for n in reversed(done):
            res = self._enqueue(
                n["compensation_type"],
                {"compensating": n["node_key"],
                 "workflow_id": workflow_id,
                 "original_result": _json_loads(
                     n.get("result_json"), None)},
                queue_id="maintenance", priority=4,
                idempotency_key=f"wf:{workflow_id}:comp:"
                                f"{n['node_key']}")
            self._store.add_audit(
                "workflow.compensation_enqueued",
                object_type="workflow", object_id=workflow_id,
                detail={"node": n["node_key"],
                        "admitted": res.admitted,
                        "task_id": res.task_id})
        self._emit("background.workflow_compensating", {
            "schema": "background.v1", "workflow_id": workflow_id,
            "compensations": len(done)})
        # after compensation is queued the workflow waits for manual
        # confirmation (or completion of compensation tasks)
        fresh = self._store.get_workflow_row(workflow_id)
        if fresh is not None and fresh["status"] == \
                WorkflowStatus.COMPENSATING.value:
            self._store.upsert_workflow({
                **{k: v for k, v in fresh.items()
                   if k not in ("namespace", "version")},
                "status": WorkflowStatus.BLOCKED.value,
                "completed_at": utcnow_iso(),
                "error_message": "compensation required",
                "version": int(fresh.get("version", 1)) + 1})
        return self.get(workflow_id)

    # -- conditions --------------------------------------------------------
    def _evaluate(self, condition: Mapping[str, Any],
                  deps: list[Mapping[str, Any]],
                  wf_input: Mapping[str, Any]) -> bool:
        """Small declarative condition language (no code exec).

        {"all": [ ... ]} | {"any": [...]} | {"eq": [path, value]} |
        {"ne": [path, value]} | {"gt": [path, value]} |
        {"exists": path} | {"not": cond}
        Path syntax: "depends.node_key.summary" or "input.x".
        """
        def resolve(path: str) -> Any:
            cur: Any = {"input": wf_input,
                        "depends": {
                            n["node_key"]: _json_loads(
                                n.get("result_json"), None)
                            for n in deps}}
            # also expose top-level keys of each dependency result
            # (e.g. depends.score.score) via the parsed result
            # deps here are dependency rows; also allow direct keys
            for part in str(path).split("."):
                if isinstance(cur, Mapping) and part in cur:
                    cur = cur[part]
                else:
                    return None
            return cur

        if not isinstance(condition, Mapping) or not condition:
            return True
        if "all" in condition:
            return all(self._evaluate(c, deps, wf_input)
                       for c in condition["all"])
        if "any" in condition:
            return any(self._evaluate(c, deps, wf_input)
                       for c in condition["any"])
        if "not" in condition:
            return not self._evaluate(condition["not"], deps, wf_input)
        for op in ("eq", "ne", "gt", "lt", "gte", "lte"):
            if op in condition:
                pair = condition[op]
                if not isinstance(pair, (list, tuple)) or \
                        len(pair) != 2:
                    raise WorkflowError(
                        f"condition {op} needs [path, value]")
                actual = resolve(pair[0])
                want = pair[1]
                try:
                    if op == "eq":
                        return actual == want
                    if op == "ne":
                        return actual != want
                    if op == "gt":
                        return actual > want
                    if op == "lt":
                        return actual < want
                    if op == "gte":
                        return actual >= want
                    return actual <= want
                except TypeError:
                    return False
        if "exists" in condition:
            return resolve(condition["exists"]) is not None
        raise WorkflowError("unknown condition operator",
                            context={"keys": sorted(condition)})

    # -- recovery ----------------------------------------------------------
    def recover(self) -> dict[str, Any]:
        """Reconcile running workflows after restart (no re-runs)."""
        stats = {"checked": 0, "relaunched": 0, "stuck": 0}
        for row in self._store.list_workflow_rows(
                status=WorkflowStatus.RUNNING.value, limit=200):
            stats["checked"] += 1
            wf_id = row["workflow_id"]
            nodes = self._store.nodes_of(wf_id)
            changed = False
            for n in nodes:
                if n["status"] == NodeStatus.RUNNING.value:
                    tid = n.get("task_id")
                    task = (self._store.get_task(tid)
                            if tid else None)
                    if task is None or task.status in (
                            TaskStatus.QUEUED,
                            TaskStatus.CLAIMED,
                            TaskStatus.RUNNING,
                            TaskStatus.SCHEDULED,
                            TaskStatus.RETRY_WAIT,
                            TaskStatus.CANCEL_REQUESTED):
                        continue    # still in flight — leave alone
                    # task ended without node update → re-sync
                    self.on_task_terminal(task)
                    changed = True
                elif n["status"] == NodeStatus.READY.value:
                    changed = True
            if changed:
                self.advance(wf_id)
                stats["relaunched"] += 1
            else:
                # verify not stuck
                nodes = self._store.nodes_of(wf_id)
                if all(n["status"] in (
                        NodeStatus.SUCCEEDED.value,
                        NodeStatus.SKIPPED.value,
                        NodeStatus.FAILED.value,
                        NodeStatus.PENDING.value,
                        NodeStatus.CANCELLED.value)
                        for n in nodes):
                    self.advance(wf_id)
                    stats["stuck"] += 1
        return stats

    def cancel(self, workflow_id: str) -> dict[str, Any]:
        row = self._store.get_workflow_row(workflow_id)
        if row is None:
            raise WorkflowNotFoundError(
                f"workflow not found: {workflow_id}")
        self._store.upsert_workflow({
            **{k: v for k, v in row.items()
               if k not in ("namespace", "version")},
            "cancel_requested": 1,
            "version": int(row.get("version", 1)) + 1})
        cancelled = 0
        for n in self._store.nodes_of(workflow_id):
            if n["status"] in (NodeStatus.PENDING.value,
                               NodeStatus.READY.value,
                               NodeStatus.WAITING_FAN_IN.value):
                self._store.update_node(n["node_id"], {
                    "status": NodeStatus.CANCELLED.value})
                cancelled += 1
            elif n["status"] == NodeStatus.RUNNING.value and \
                    n.get("task_id"):
                task = self._store.get_task(n["task_id"])
                if task is not None and not task.is_terminal:
                    # request via callback if provided
                    if self._cancel_task is not None:
                        self._cancel_task(task.task_id)
        fresh = self._store.get_workflow_row(workflow_id)
        assert fresh is not None
        self._store.upsert_workflow({
            **{k: v for k, v in fresh.items()
               if k not in ("namespace", "version")},
            "status": WorkflowStatus.CANCELLED.value,
            "completed_at": utcnow_iso(),
            "version": int(fresh.get("version", 1)) + 1})
        self._emit("background.workflow_cancelled", {
            "schema": "background.v1", "workflow_id": workflow_id,
            "nodes_cancelled": cancelled})
        return self.get(workflow_id)

    # optional injection for cancellation of running step tasks
    _cancel_task: Callable[[str], Any] | None = None

    def set_cancel_hook(self, fn: Callable[[str], Any]) -> None:
        self._cancel_task = fn

    def status(self) -> dict[str, Any]:
        running = len(self._store.list_workflow_rows(
            status=WorkflowStatus.RUNNING.value, limit=500))
        return {"running": running, "advanced_total": self._advanced,
                "max_nodes": self._max_nodes,
                "max_depth": self._max_depth,
                "max_fan_out": self._max_fan_out}
