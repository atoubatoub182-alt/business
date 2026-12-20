"""Phase 3 quant errors — explicit, typed, never swallowed."""

from __future__ import annotations

from typing import Any


class QuantError(Exception):
    """Base error for the quantitative foundation."""

    def __init__(self, message: str, *,
                 context: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.context = context or {}


class ExpressionError(QuantError):
    """Expression language parse/validation failure."""


class StrategyValidationError(QuantError):
    """Strategy specification failed validation."""


class StrategyStateError(QuantError):
    """Illegal strategy lifecycle transition."""


class SnapshotError(QuantError):
    """Dataset snapshot could not be created or loaded."""


class FeatureError(QuantError):
    """Feature computation failure."""


class BoundsError(QuantError):
    """A resource bound (count, depth, range) was exceeded."""
