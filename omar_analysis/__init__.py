"""omar_analysis — Group C: analysis engine.

Fundamentals (explicit formulas, Decimal), technicals (no
look-ahead, warm-ups), valuation (assumptions visible), macro
(relationship classes kept apart).
"""

from __future__ import annotations

from .errors import (
    AnalysisError,
    InsufficientDataError,
    ValuationError,
)
from .fundamentals import FundamentalReport, FundamentalService
from .macro import MacroService, RelationshipClass, relationship_class
from .module import AnalysisModule
from .store import AnalysisStore
from .technical import TechnicalService
from .valuation import ValuationService

__all__ = [
    "AnalysisModule",
    "FundamentalService", "FundamentalReport",
    "TechnicalService", "ValuationService", "MacroService",
    "RelationshipClass", "relationship_class", "AnalysisStore",
    "AnalysisError", "ValuationError", "InsufficientDataError",
]
