"""Unified health reporting for core, modules, services and dependencies."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from .redaction import redact


class HealthStatus(str, Enum):
    OK = "OK"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"
    STOPPED = "STOPPED"
    UNKNOWN = "UNKNOWN"


#: Roll-up precedence: worse status wins when aggregating components.
_STATUS_RANK: dict[HealthStatus, int] = {
    HealthStatus.OK: 0,
    HealthStatus.STOPPED: 1,
    HealthStatus.UNKNOWN: 2,
    HealthStatus.DEGRADED: 3,
    HealthStatus.FAILED: 4,
}


def worst_status(statuses: list[HealthStatus]) -> HealthStatus:
    if not statuses:
        return HealthStatus.UNKNOWN
    return max(statuses, key=lambda s: _STATUS_RANK[s])


@dataclass(frozen=True)
class HealthComponent:
    """Health of a single named component (core, module, service group...)."""

    name: str
    status: HealthStatus
    message: str = ""
    details: Mapping[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status.value,
            "message": self.message,
            "details": redact(dict(self.details)),
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class HealthReport:
    """Aggregated health report."""

    status: HealthStatus
    components: tuple[HealthComponent, ...]
    generated_at: float = field(default_factory=time.time)

    def component(self, name: str) -> HealthComponent | None:
        for c in self.components:
            if c.name == name:
                return c
        return None

    @property
    def ok(self) -> bool:
        return self.status is HealthStatus.OK

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "generated_at": self.generated_at,
            "components": [c.as_dict() for c in self.components],
        }
