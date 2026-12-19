"""Typed error hierarchy for the finance domain (code-based, like
Phase 1 modules). Every error carries a stable machine code."""

from __future__ import annotations

from typing import Any, Mapping

from omar_core.errors import OmarError


class FinanceError(OmarError):
    code = "FINANCE_ERROR"


class InstrumentNotFoundError(FinanceError):
    code = "INSTRUMENT_NOT_FOUND"


class InstrumentValidationError(FinanceError):
    code = "INSTRUMENT_INVALID"


class AmbiguousInstrumentError(FinanceError):
    code = "INSTRUMENT_AMBIGUOUS"

    def __init__(self, message: str, *, candidates: tuple[str, ...] = (),
                 context: Mapping[str, Any] | None = None) -> None:
        ctx = dict(context or {})
        ctx["candidates"] = list(candidates)
        super().__init__(message, context=ctx)
        self.candidates = tuple(candidates)


class InstrumentConflictError(FinanceError):
    code = "INSTRUMENT_CONFLICT"


class CurrencyError(FinanceError):
    code = "CURRENCY_ERROR"


class CurrencyMismatchError(CurrencyError):
    code = "CURRENCY_MISMATCH"


class CalendarError(FinanceError):
    code = "CALENDAR_ERROR"


class CapabilityError(FinanceError):
    code = "CAPABILITY_ERROR"


class MarketDataError(FinanceError):
    code = "MARKET_DATA_ERROR"


class BarValidationError(MarketDataError):
    code = "BAR_INVALID"


class QualityError(MarketDataError):
    code = "QUALITY_ERROR"


class AnalysisError(FinanceError):
    code = "ANALYSIS_ERROR"


class CalculationError(AnalysisError):
    code = "CALCULATION_ERROR"


class InsufficientDataError(AnalysisError):
    code = "INSUFFICIENT_DATA"


class ValuationError(AnalysisError):
    code = "VALUATION_ERROR"


class ValuationInputError(ValuationError):
    code = "VALUATION_INPUT_INVALID"


class ScreeningError(FinanceError):
    code = "SCREENING_ERROR"


class ScreenExpressionError(ScreeningError):
    code = "SCREEN_EXPRESSION_INVALID"


class ResearchError(FinanceError):
    code = "RESEARCH_ERROR"


class ResearchNotFoundError(ResearchError):
    code = "RESEARCH_NOT_FOUND"


class NewsError(FinanceError):
    code = "NEWS_ERROR"


class IntelligenceError(FinanceError):
    code = "INTELLIGENCE_ERROR"


class AgentError(IntelligenceError):
    code = "AGENT_ERROR"


class BudgetGateError(IntelligenceError):
    """Re-exported semantics: AI must fail closed, never bypass."""
    code = "AI_BUDGET_GATE"
