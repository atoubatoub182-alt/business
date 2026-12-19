"""omar_finance — Group A: canonical financial instruments.

Public surface: canonical identity for the nine asset classes,
resolution that never guesses, money (Decimal), market calendars,
and honest provider capability declarations.
"""

from __future__ import annotations

from .calendars import (
    CalendarRegistry,
    MarketCalendar,
    calendar_from_config,
    us_holidays,
)
from .capabilities import CapabilityService
from .errors import (
    AmbiguousInstrumentError,
    CalendarError,
    CapabilityError,
    CurrencyError,
    CurrencyMismatchError,
    FinanceError,
    InstrumentConflictError,
    InstrumentNotFoundError,
    InstrumentValidationError,
)
from .instruments import CanonicalInstrument, InstrumentService
from .module import FinanceModule
from .money import Money, minor_units, to_decimal, validate_currency
from .store import FinanceStore
from .symbols import (
    normalize_exchange,
    normalize_symbol,
    search_key,
    symbol_variants,
)
from .types import (
    AssetClass,
    ExchangeInfo,
    InstrumentStatus,
    LIVE_STATUSES,
    MatchedBy,
    ProviderCapability,
    ResolutionResult,
    ResolutionStatus,
    SymbolChange,
    from_acquire,
    to_acquire,
)

__all__ = [
    # module
    "FinanceModule",
    # instruments
    "InstrumentService", "CanonicalInstrument",
    "AssetClass", "InstrumentStatus", "LIVE_STATUSES",
    "ResolutionResult", "ResolutionStatus", "MatchedBy",
    "SymbolChange", "ExchangeInfo", "ProviderCapability",
    # symbols / money
    "normalize_symbol", "normalize_exchange", "search_key",
    "symbol_variants", "Money", "validate_currency", "minor_units",
    "to_decimal",
    # calendars
    "CalendarRegistry", "MarketCalendar", "calendar_from_config",
    "us_holidays",
    # capabilities
    "CapabilityService",
    # conversions / store
    "to_acquire", "from_acquire", "FinanceStore",
    # errors
    "FinanceError", "InstrumentNotFoundError",
    "InstrumentValidationError", "AmbiguousInstrumentError",
    "InstrumentConflictError", "CurrencyError", "CurrencyMismatchError",
    "CalendarError", "CapabilityError",
]
