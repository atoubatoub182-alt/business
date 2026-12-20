"""Backtests must not reuse a snapshot for a different selection."""
from unittest.mock import Mock
import pytest
from omar_backtest import BacktestConfig, BacktestEngine, BacktestError
from omar_quant.errors import SnapshotError
from omar_quant.types import SnapshotRef


def test_reused_snapshot_selection_and_content_verified():
    ref = SnapshotRef(snapshot_id='snap', created_at='', instruments=('a',), interval='1d', start='2025-01-01', end='2025-02-01', content_hash='hash')
    snapshots = Mock()
    snapshots.get.return_value = ref
    engine = BacktestEngine(None, None, snapshots)
    cfg = BacktestConfig(instruments=('a',), interval='1d', start=ref.start, end=ref.end, snapshot_id='snap')
    assert engine._resolve_snapshot(('a',), cfg) == ref
    snapshots.load.assert_called_once_with(ref, verify=True)
    with pytest.raises(BacktestError, match='selection'):
        engine._resolve_snapshot(('b',), cfg)
    snapshots.load.side_effect = SnapshotError('changed')
    with pytest.raises(BacktestError, match='verification failed'):
        engine._resolve_snapshot(('a',), cfg)


def test_adjustment_caps_actions_at_backtest_end():
    from omar_market.types import Bar
    from omar_market.actions import CorporateActionService
    from omar_market.types import CorporateAction, ActionType
    action = CorporateAction('a', ActionType.SPLIT, '2025-03-01T00:00:00+00:00', ratio=2, action_id='future')
    service = CorporateActionService(Mock())
    service.splits = Mock(return_value=[action])
    engine = BacktestEngine(None, None, None, actions=service)
    bar = Bar('a', '1d', '2025-01-01T00:00:00+00:00', 100, 100, 100, 100, 1)
    assert engine._adjust('a', [bar], through='2025-02-01T00:00:00+00:00')[0].close == 100


def test_adjustment_failure_is_not_silently_ignored():
    actions = Mock()
    actions.adjust_prices.side_effect = RuntimeError('failure')
    engine = BacktestEngine(None, None, None, actions=actions)
    with pytest.raises(BacktestError, match='adjustment failed'):
        engine._adjust('a', [], through='2025-02-01T00:00:00+00:00')
