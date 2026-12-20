"""omar_market — Group B: market data intelligence.

Normalized OHLCV with raw preservation, conflict accounting,
measurable quality, explicit availability, corporate actions.
"""

from __future__ import annotations

from .actions import CorporateActionService
from .availability import AvailabilityService
from .bars import BarService
from .module import MarketModule
from .normalize import (
    bars_equal,
    bar_id,
    detect_gaps,
    normalize_bar,
    parse_timestamp,
)
from .quality import FRESHNESS_SECONDS, QualityService
from .store import MarketStore
from .types import (
    ActionType,
    AvailabilityReport,
    AvailabilityStatus,
    Bar,
    CorporateAction, CorporateActionRevision,
    IngestReport,
    ObservationFlag,
    QualityReport,
    Quote,
)

__all__ = [
    "MarketModule",
    "BarService", "QualityService", "AvailabilityService",
    "CorporateActionService", "MarketStore",
    "Bar", "Quote", "CorporateAction", "CorporateActionRevision", "ActionType",
    "AvailabilityStatus", "AvailabilityReport",
    "QualityReport", "IngestReport", "ObservationFlag",
    "normalize_bar", "parse_timestamp", "bar_id", "bars_equal",
    "detect_gaps", "FRESHNESS_SECONDS",
]
