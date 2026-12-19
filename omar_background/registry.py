"""TaskRegistry — the only path to executing code.

Handlers must be **explicitly registered** with a validated schema;
a task row that merely contains a function name can never cause an
import or ``eval``.  Registration is versioned and capability-checked.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from .errors import (
    HandlerAlreadyRegisteredError,
    HandlerNotRegisteredError,
    TaskValidationError,
)
from .types import (
    DeliveryGuarantee,
    FailureCategory,
    RetryPolicy,
    SideEffect,
    TimeoutPolicy,
    validate_payload,
)

# Handler signature: fn(payload, context) -> Any  (sync)
Handler = Callable[[Mapping[str, Any], "TaskContext"], Any]


@dataclass(frozen=True)
class TaskHandlerSpec:
    task_type: str
    handler: Handler
    version: str = "1"
    payload_schema: Mapping[str, Any] | None = None  # {field: type}
    payload_required: tuple[str, ...] = ()
    side_effect: SideEffect = SideEffect.IDEMPOTENT
    retry_policy: RetryPolicy | None = None
    timeout: TimeoutPolicy | None = None
    max_concurrency: int = 0
    description: str = ""
    delivery_guarantee: DeliveryGuarantee = \
        DeliveryGuarantee.AT_LEAST_ONCE

    @property
    def key(self) -> tuple[str, str]:
        return (self.task_type, self.version)


@dataclass
class TaskContext:
    """Execution context passed to handlers (data, never code)."""

    task_id: str
    task_type: str
    attempt: int
    worker_id: str
    correlation_id: str | None = None
    workflow_id: str | None = None
    cancel_token: Any = None
    deadline_epoch: int = 0
    services: Mapping[str, Any] = field(default_factory=dict)
    _heartbeat: Callable[[], bool] | None = field(
        default=None, repr=False)

    def heartbeat(self) -> bool:
        if self._heartbeat is not None:
            return self._heartbeat()
        return True

    @property
    def cancelled(self) -> bool:
        return bool(self.cancel_token is not None
                    and self.cancel_token.cancelled)

    def raise_if_cancelled(self) -> None:
        if self.cancel_token is not None:
            self.cancel_token.raise_if_cancelled()


class TaskRegistry:
    """Registry of validated, versioned task handlers."""

    def __init__(self, *, max_handlers: int = 500) -> None:
        self._handlers: dict[tuple[str, str], TaskHandlerSpec] = {}
        self._by_type: dict[str, str] = {}     # type → default version
        self._max = max_handlers

    # -- registration ------------------------------------------------------
    def register(self, spec: TaskHandlerSpec) -> TaskHandlerSpec:
        if not spec.task_type or len(spec.task_type) > 128:
            raise TaskValidationError("invalid task_type for registration")
        if (spec.task_type, spec.version) in self._handlers:
            raise HandlerAlreadyRegisteredError(
                f"handler {spec.task_type}@{spec.version} already "
                "registered",
                context={"task_type": spec.task_type,
                         "version": spec.version})
        if not callable(spec.handler):
            raise TaskValidationError("handler must be callable")
        sig = inspect.signature(spec.handler)
        params = [p for p in sig.parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD,
                                p.KEYWORD_ONLY)]
        if len(params) < 2:
            raise TaskValidationError(
                "handler must accept (payload, context)",
                context={"task_type": spec.task_type,
                         "params": [p.name for p in params]})
        if len(self._handlers) >= self._max:
            raise TaskValidationError("handler registry full",
                                      context={"max": self._max})
        # payload schema sanity: declared types must be JSON names
        if spec.payload_schema:
            allowed = {"object", "array", "string", "number",
                       "integer", "boolean", "null"}
            bad = sorted(set(spec.payload_schema.values()) - allowed)
            if bad:
                raise TaskValidationError(
                    "payload_schema declares unknown types",
                    context={"bad": bad, "allowed": sorted(allowed)})
        self._handlers[spec.key] = spec
        # newest registration becomes the default version
        self._by_type[spec.task_type] = spec.version
        return spec

    def register_handler(
        self,
        task_type: str,
        handler: Handler,
        *,
        version: str = "1",
        payload_schema: Mapping[str, Any] | None = None,
        payload_required: Sequence[str] = (),   # type: ignore[name-defined] # noqa: F821
        side_effect: SideEffect | str = SideEffect.IDEMPOTENT,
        retry_policy: RetryPolicy | None = None,
        timeout: TimeoutPolicy | None = None,
        max_concurrency: int = 0,
        description: str = "",
    ) -> TaskHandlerSpec:
        se = (side_effect if isinstance(side_effect, SideEffect)
              else SideEffect(str(side_effect)))
        spec = TaskHandlerSpec(
            task_type=task_type, handler=handler, version=str(version),
            payload_schema=payload_schema,
            payload_required=tuple(payload_required),
            side_effect=se, retry_policy=retry_policy,
            timeout=timeout, max_concurrency=int(max_concurrency),
            description=str(description)[:500])
        return self.register(spec)

    def unregister(self, task_type: str, version: str | None = None
                   ) -> bool:
        ver = version or self._by_type.get(task_type)
        if ver is None:
            return False
        existed = self._handlers.pop((task_type, ver), None) is not None
        if existed and self._by_type.get(task_type) == ver:
            # fall back to any remaining version
            remaining = [v for (t, v) in self._handlers
                         if t == task_type]
            if remaining:
                self._by_type[task_type] = remaining[-1]
            else:
                self._by_type.pop(task_type, None)
        return existed

    # -- lookup ------------------------------------------------------------
    def get(self, task_type: str, version: str | None = None
            ) -> TaskHandlerSpec:
        ver = version or self._by_type.get(task_type)
        spec = None if ver is None else self._handlers.get(
            (task_type, ver))
        if spec is None:
            raise HandlerNotRegisteredError(
                f"no registered handler for {task_type!r}",
                context={"task_type": task_type, "version": version,
                         "registered": sorted(self._by_type)})
        return spec

    def has(self, task_type: str, version: str | None = None) -> bool:
        try:
            self.get(task_type, version)
            return True
        except HandlerNotRegisteredError:
            return False

    def types(self) -> list[str]:
        return sorted(self._by_type)

    def specs(self) -> list[TaskHandlerSpec]:
        return [self._handlers[k] for k in sorted(self._handlers)]

    # -- validation --------------------------------------------------------
    def validate_payload(self, task_type: str, payload: Any, *,
                         version: str | None = None,
                         max_bytes: int = 65536) -> dict[str, Any]:
        spec = self.get(task_type, version)
        data = validate_payload(payload, max_bytes=max_bytes)
        for req in spec.payload_required:
            if req not in data:
                raise TaskValidationError(
                    f"missing required payload field {req!r}",
                    context={"task_type": task_type, "field": req})
        if spec.payload_schema:
            for key, expected in spec.payload_schema.items():
                if key not in data:
                    continue
                if not _json_type_ok(data[key], expected):
                    raise TaskValidationError(
                        f"payload field {key!r} must be {expected}",
                        context={"task_type": task_type, "field": key,
                                 "expected": expected,
                                 "actual": type(data[key]).__name__})
        return data

    def status(self) -> dict[str, Any]:
        return {
            "handlers_registered": len(self._handlers),
            "task_types": self.types(),
            "detail": [
                {"task_type": s.task_type, "version": s.version,
                 "side_effect": s.side_effect.value,
                 "description": s.description}
                for s in self.specs()],
        }


def _json_type_ok(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected in ("number",):
        return isinstance(value, (int, float)) and not isinstance(
            value, bool)
    if expected in ("integer",):
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, Mapping)
    if expected == "array":
        return isinstance(value, (list, tuple))
    if expected == "null":
        return value is None
    return True
