"""Validated configuration for the background engine.

Invalid configuration fails clearly at startup
(:class:`BackgroundConfigError`) — never a silent fallback to unsafe
defaults.  Settings that require a restart are documented in
``docs/background/configuration.md``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from .errors import BackgroundConfigError
from .types import MissedRunPolicy, Priority, RetryPolicy


@dataclass(frozen=True)
class BackgroundConfig:
    enabled: bool = True
    namespace: str = "background"

    # workers (restart required)
    worker_count: int = 2
    heartbeat_interval_seconds: float = 5.0
    lease_seconds: float = 30.0
    tick_interval_seconds: float = 0.05     # scheduler/dispatch wait

    # queues / admission
    max_pending_tasks: int = 5000
    default_queue_capacity: int = 1000
    max_payload_bytes: int = 65536
    max_result_inline_bytes: int = 8192
    aging_seconds: float = 30.0             # low-priority boost step
    aging_max_boost: int = 3                # priority levels gained
    fair_round_robin: bool = True

    # limits
    global_concurrency: int = 8
    per_type_concurrency: int = 4
    max_fan_out: int = 50
    max_workflow_nodes: int = 200
    max_workflow_depth: int = 20

    # retries / timeouts (defaults; per-task overrides allowed)
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    default_timeout_seconds: float = 300.0

    # scheduler
    scheduler_tick_seconds: float = 0.1
    missed_run_policy: str = MissedRunPolicy.SKIP.value
    max_catchup: int = 5

    # outbox
    outbox_batch_size: int = 50
    outbox_poll_seconds: float = 0.1
    outbox_max_attempts: int = 5

    # recovery
    auto_recovery: bool = True
    unsafe_interrupt_action: str = "dead_letter"  # dead_letter|fail

    # security
    max_task_type_length: int = 128
    redact_logs: bool = True

    def __post_init__(self) -> None:
        def _pos(name: str, value: float, *, allow_zero: bool = True
                 ) -> None:
            if value < 0 or (value == 0 and not allow_zero):
                raise BackgroundConfigError(
                    f"{name} must be {'>= 0' if allow_zero else '> 0'}",
                    context={"setting": name, "value": value})

        if not 0 <= self.worker_count <= 64:
            raise BackgroundConfigError(
                "worker_count must be within 0..64",
                context={"value": self.worker_count})
        _pos("heartbeat_interval_seconds", self.heartbeat_interval_seconds,
             allow_zero=False)
        if self.lease_seconds < self.heartbeat_interval_seconds:
            raise BackgroundConfigError(
                "lease_seconds must be >= heartbeat_interval_seconds",
                context={"lease": self.lease_seconds,
                         "heartbeat": self.heartbeat_interval_seconds})
        _pos("max_pending_tasks", self.max_pending_tasks, allow_zero=False)
        _pos("default_queue_capacity", self.default_queue_capacity,
             allow_zero=False)
        _pos("max_payload_bytes", self.max_payload_bytes, allow_zero=False)
        if self.global_concurrency < 1:
            raise BackgroundConfigError("global_concurrency must be >= 1")
        if self.per_type_concurrency < 1:
            raise BackgroundConfigError("per_type_concurrency must be >= 1")
        if self.max_fan_out < 1 or self.max_workflow_nodes < 1 or \
                self.max_workflow_depth < 1:
            raise BackgroundConfigError(
                "workflow limits must be >= 1")
        if self.outbox_batch_size < 1:
            raise BackgroundConfigError("outbox_batch_size must be >= 1")
        try:
            MissedRunPolicy(self.missed_run_policy)
        except ValueError as exc:
            raise BackgroundConfigError(
                f"invalid missed_run_policy {self.missed_run_policy!r}",
                context={"allowed": [m.value for m in MissedRunPolicy]}
            ) from exc
        if self.unsafe_interrupt_action not in ("dead_letter", "fail"):
            raise BackgroundConfigError(
                "unsafe_interrupt_action must be dead_letter|fail")
        if not self.namespace or len(self.namespace) > 64:
            raise BackgroundConfigError("namespace must be 1..64 chars")

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any] | None
                     ) -> "BackgroundConfig":
        """Build from module config subtree; unknown keys rejected."""
        if not data:
            return cls()
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        unknown = sorted(set(data) - known)
        if unknown:
            raise BackgroundConfigError(
                "unknown background settings",
                context={"unknown": unknown,
                         "known": sorted(known)})
        kwargs: dict[str, Any] = dict(data)
        retry_raw = kwargs.pop("retry", None)
        if retry_raw is not None:
            if not isinstance(retry_raw, Mapping):
                raise BackgroundConfigError(
                    "retry must be an object")
            allowed = set(RetryPolicy.__dataclass_fields__)
            bad = sorted(set(retry_raw) - allowed)
            if bad:
                raise BackgroundConfigError(
                    "unknown retry settings", context={"unknown": bad})
            try:
                kwargs["retry"] = RetryPolicy(**dict(retry_raw))
            except Exception as exc:  # noqa: BLE001 — config surface
                raise BackgroundConfigError(
                    f"invalid retry settings: {exc}") from exc
        try:
            return cls(**kwargs)
        except TypeError as exc:
            raise BackgroundConfigError(
                f"invalid background configuration: {exc}") from exc

    def with_overrides(self, **kwargs: Any) -> "BackgroundConfig":
        return replace(self, **kwargs)

    def as_dict(self) -> dict[str, Any]:
        from dataclasses import asdict
        return asdict(self)
