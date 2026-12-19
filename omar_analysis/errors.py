"""Analysis-specific errors (extends omar_finance error taxonomy)."""

from __future__ import annotations

from typing import Any, Mapping


class AnalysisError(ValueError):
    """Base class for fundamental/technical/valuation/macro errors."""

    def __init__(self, message: str = "", *,
                 context: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.context: dict[str, Any] = dict(context or {})

    def __str__(self) -> str:
        base = super().__str__()
        if self.context:
            return f"{base} | context={self.context}"
        return base


class ValuationError(AnalysisError):
    """Invalid valuation assumptions (e.g. wacc <= terminal growth)."""


class InsufficientDataError(AnalysisError):
    """Not enough observations — compute nothing rather than guess."""
