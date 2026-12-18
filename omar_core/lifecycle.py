"""Explicit lifecycle state machines for modules and the core engine.

Every state change goes through :func:`assert_module_transition` or
:func:`assert_core_transition`.  Invalid transitions raise
:class:`~omar_core.errors.InvalidTransitionError` /
:class:`~omar_core.errors.CoreStateError` and never mutate state.

State transition tables are module level constants so they can be
inspected by tests, documentation generators and future tooling.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from .errors import CoreStateError, InvalidTransitionError


class ModuleState(str, Enum):
    """Lifecycle states of a registered module."""

    DISCOVERED = "DISCOVERED"
    VALIDATED = "VALIDATED"
    REGISTERED = "REGISTERED"
    INITIALIZING = "INITIALIZING"
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    FAILED = "FAILED"
    REMOVED = "REMOVED"


#: Allowed module state transitions.  Anything not listed is invalid.
MODULE_TRANSITIONS: dict[ModuleState, frozenset[ModuleState]] = {
    ModuleState.DISCOVERED: frozenset(
        {ModuleState.VALIDATED, ModuleState.FAILED, ModuleState.REMOVED}
    ),
    ModuleState.VALIDATED: frozenset(
        {ModuleState.REGISTERED, ModuleState.FAILED, ModuleState.REMOVED}
    ),
    ModuleState.REGISTERED: frozenset(
        {
            ModuleState.INITIALIZING,
            ModuleState.STOPPED,
            ModuleState.FAILED,
            ModuleState.REMOVED,
        }
    ),
    ModuleState.INITIALIZING: frozenset(
        {ModuleState.ACTIVE, ModuleState.FAILED, ModuleState.STOPPING}
    ),
    ModuleState.ACTIVE: frozenset(
        {ModuleState.SUSPENDED, ModuleState.STOPPING, ModuleState.FAILED}
    ),
    ModuleState.SUSPENDED: frozenset(
        {ModuleState.ACTIVE, ModuleState.STOPPING, ModuleState.FAILED}
    ),
    ModuleState.STOPPING: frozenset({ModuleState.STOPPED, ModuleState.FAILED}),
    ModuleState.STOPPED: frozenset({ModuleState.INITIALIZING, ModuleState.REMOVED}),
    ModuleState.FAILED: frozenset(
        {ModuleState.INITIALIZING, ModuleState.STOPPED, ModuleState.REMOVED}
    ),
    ModuleState.REMOVED: frozenset(),
}


class CoreState(str, Enum):
    """Lifecycle states of the central core engine."""

    CREATED = "CREATED"
    INITIALIZING = "INITIALIZING"
    RUNNING = "RUNNING"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    SHUTTING_DOWN = "SHUTTING_DOWN"
    STOPPED = "STOPPED"


CORE_TRANSITIONS: dict[CoreState, frozenset[CoreState]] = {
    CoreState.CREATED: frozenset({CoreState.INITIALIZING, CoreState.STOPPED}),
    CoreState.INITIALIZING: frozenset(
        {
            CoreState.RUNNING,
            CoreState.DEGRADED,
            CoreState.FAILED,
            CoreState.SHUTTING_DOWN,
        }
    ),
    CoreState.RUNNING: frozenset(
        {CoreState.DEGRADED, CoreState.SHUTTING_DOWN, CoreState.FAILED}
    ),
    CoreState.DEGRADED: frozenset(
        {CoreState.RUNNING, CoreState.SHUTTING_DOWN, CoreState.FAILED}
    ),
    CoreState.FAILED: frozenset({CoreState.INITIALIZING, CoreState.SHUTTING_DOWN, CoreState.STOPPED}),
    CoreState.SHUTTING_DOWN: frozenset({CoreState.STOPPED, CoreState.FAILED}),
    CoreState.STOPPED: frozenset({CoreState.INITIALIZING}),
}


def assert_module_transition(current: ModuleState, target: ModuleState) -> None:
    """Raise :class:`InvalidTransitionError` unless ``current -> target`` is legal."""
    if current is target:
        raise InvalidTransitionError(
            f"Module already in state {current.value}; no-op transitions are rejected",
            context={"current": current.value, "target": target.value},
        )
    allowed = MODULE_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise InvalidTransitionError(
            f"Invalid module transition {current.value} -> {target.value}",
            context={
                "current": current.value,
                "target": target.value,
                "allowed": sorted(s.value for s in allowed),
            },
        )


def assert_core_transition(current: CoreState, target: CoreState) -> None:
    """Raise :class:`CoreStateError` unless ``current -> target`` is legal."""
    if current is target:
        raise CoreStateError(
            f"Core already in state {current.value}; no-op transitions are rejected",
            context={"current": current.value, "target": target.value},
        )
    allowed = CORE_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise CoreStateError(
            f"Invalid core transition {current.value} -> {target.value}",
            context={
                "current": current.value,
                "target": target.value,
                "allowed": sorted(s.value for s in allowed),
            },
        )


@dataclass(frozen=True)
class HistoryRecord:
    """One observed state transition (used for module and core history)."""

    entity: str
    from_state: str
    to_state: str
    timestamp: float
    reason: str = ""
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "entity": self.entity,
            "from_state": self.from_state,
            "to_state": self.to_state,
            "timestamp": self.timestamp,
            "reason": self.reason,
            "error": self.error,
        }
