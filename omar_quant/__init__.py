"""omar_quant — Phase 3 quantitative foundation.

Declarative strategies, restricted expression language, causal
feature pipeline, dataset snapshots. Simulation-only: nothing in
this package places orders or contacts a broker.
"""

from .errors import (BoundsError, ExpressionError, FeatureError,
                     QuantError, SnapshotError, StrategyStateError,
                     StrategyValidationError)
from .expressions import (FUNCTIONS, MAX_DEPTH, MAX_NODES,
                          MAX_TOKENS, evaluate, materialise,
                          parse, ternary)
from .features import FEATURE_KINDS, FeatureService
from .module import QuantModule, SERVICE_FEATURES, \
    SERVICE_SNAPSHOT, SERVICE_STRATEGIES
from .snapshot import DatasetSnapshotService
from .store import QuantStore
from .strategy import (StrategyRegistry, StrategySpec,
                       TEMPLATES, ValidationReport, make_template,
                       validate_spec)
from .types import (Action, INTERVALS, SIMULATION_MODE, Side,
                    FeatureDef, FeatureValue, Lifecycle,
                    OrderIntent, ParamDef, Signal, SnapshotRef)

__all__ = [
    "BoundsError", "ExpressionError", "FeatureError", "QuantError",
    "SnapshotError", "StrategyStateError", "StrategyValidationError",
    "FUNCTIONS", "MAX_DEPTH", "MAX_NODES", "MAX_TOKENS",
    "evaluate", "materialise", "parse", "ternary",
    "FEATURE_KINDS", "FeatureService",
    "QuantModule", "SERVICE_FEATURES", "SERVICE_SNAPSHOT",
    "SERVICE_STRATEGIES", "DatasetSnapshotService", "QuantStore",
    "StrategyRegistry", "StrategySpec", "TEMPLATES",
    "ValidationReport", "make_template", "validate_spec",
    "Action", "INTERVALS", "SIMULATION_MODE", "Side", "FeatureDef",
    "FeatureValue", "Lifecycle", "OrderIntent", "ParamDef",
    "Signal", "SnapshotRef",
]
