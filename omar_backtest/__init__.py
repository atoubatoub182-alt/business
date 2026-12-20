"""omar_backtest — historical simulation, execution, accounting,
risk (Phase 3 Groups C–F).

STRICTLY SIMULATED: orders/positions/cash exist only inside this
engine. There is no broker connectivity of any kind.
"""

from .engine import (BacktestConfig, BacktestEngine, BacktestError,
                     BacktestResult, SOFTWARE_VERSION)
from .execution import (ExecutionConfig, ExecutionEngine,
                        ExecutionError, OrderStatus, SimOrder,
                        TRANSITIONS)
from .module import BacktestModule, SERVICE_ENGINE, SERVICE_EXECUTION
from .portfolio import (AccountingError, Fill, Portfolio, Position)
from .risk import (MIN_SAMPLES, Metric, beta, calmar,
                   correlation, downside_deviation, evaluate_all,
                   expected_shortfall, historical_var, max_drawdown,
                   profit_factor, sharpe, sortino, total_return,
                   volatility, win_stats, cagr)
from .sizing import SizingError, SizingResult, size_position
from .store import BacktestStore

__all__ = [
    "BacktestConfig", "BacktestEngine", "BacktestError",
    "BacktestResult", "SOFTWARE_VERSION",
    "ExecutionConfig", "ExecutionEngine", "ExecutionError",
    "OrderStatus", "SimOrder", "TRANSITIONS",
    "BacktestModule", "SERVICE_ENGINE", "SERVICE_EXECUTION",
    "AccountingError", "Fill", "Portfolio", "Position",
    "MIN_SAMPLES", "Metric", "beta", "calmar", "correlation",
    "downside_deviation", "evaluate_all", "expected_shortfall",
    "historical_var", "max_drawdown", "profit_factor", "sharpe",
    "sortino", "total_return", "volatility", "win_stats", "cagr",
    "SizingError", "SizingResult", "size_position",
    "BacktestStore",
]
