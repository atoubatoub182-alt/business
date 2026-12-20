"""Independent ledger examples and explicit safety boundaries.

These tests do not certify point-in-time availability or a complete backtest
corporate-action methodology; the existing data contract lacks those fields.
"""
from decimal import Decimal as D
from unittest.mock import Mock
import pytest

from omar_backtest import AccountingError, BacktestConfig, BacktestEngine, BacktestError, Fill, Portfolio
from omar_finance.errors import MarketDataError
from omar_market.actions import CorporateActionService
from omar_market.types import ActionType, Bar, CorporateAction


def fill(side, quantity, price, ts):
    return Fill(ts=ts, instrument_id='X', side=side, quantity=D(quantity),
                price=D(price), fee=D('0'))


def test_split_then_dividend_sell_independent_accounting():
    p = Portfolio(initial_cash=D('10000'))
    p.apply_fill(fill('buy', '100', '50', '1'))
    p.apply_split('X', D('2'), '2')
    # 100 shares x $50 become 200 x $25, preserving $5000 basis.
    assert p.positions['X'].quantity == D('200')
    assert p.positions['X'].avg_price == D('25')
    assert p.equity({'X': D('25')}) == D('10000')
    p.apply_dividend('X', D('1'), '3')
    p.apply_fill(fill('sell', '50', '30', '4'))
    assert p.cash == D('6700')
    assert p.positions['X'].quantity == D('150')
    assert p.positions['X'].realized_pnl == D('250')
    assert p.positions['X'].unrealized(D('30')) == D('750')
    assert p.equity({'X': D('30')}) == D('11200')
    assert p.reconcile({'X': D('30')})['ok']


def test_dividend_then_reverse_split_and_multiple_splits_reconcile():
    p = Portfolio(initial_cash=D('1000'))
    p.apply_fill(fill('buy', '10', '10', '1'))
    p.apply_dividend('X', D('2'), '2')
    p.apply_split('X', D('0.5'), '3')
    assert p.positions['X'].quantity == D('5')
    assert p.positions['X'].avg_price == D('20')
    assert p.cash == D('920')
    assert p.equity({'X': D('20')}) == D('1020')
    p.apply_split('X', D('3'), '4')
    assert p.positions['X'].quantity == D('15')
    assert p.reconcile({'X': D('7')})['ok']


def test_fractional_reverse_split_no_cash_in_lieu():
    p = Portfolio(initial_cash=D('100'))
    p.apply_fill(fill('buy', '3', '10', '1'))
    p.apply_split('X', D('0.5'), '2')
    assert p.positions['X'].quantity == D('1.5')
    assert p.positions['X'].avg_price == D('20')
    assert p.cash == D('70')
    assert p.reconcile({'X': D('20')})['ok']


def test_split_ledger_tamper_detected():
    p = Portfolio(initial_cash=D('100'))
    p.apply_fill(fill('buy', '3', '10', '1'))
    p.apply_split('X', D('2'), '2')
    p.events[-1]['qty_after'] = '7'
    with pytest.raises(AccountingError, match='split ledger'):
        p.reconcile({'X': D('5')})


@pytest.mark.parametrize('ratio', [D('0'), D('-1'), D('NaN'), D('Infinity')])
def test_invalid_split_does_not_mutate_position(ratio):
    p = Portfolio(initial_cash=D('100'))
    p.apply_fill(fill('buy', '3', '10', '1'))
    with pytest.raises(AccountingError):
        p.apply_split('X', ratio, '2')
    assert p.positions['X'].quantity == D('3')


def test_overdraft_failure_does_not_mutate_accounting():
    p = Portfolio(initial_cash=D('100'))
    with pytest.raises(AccountingError):
        p.apply_fill(fill('buy', '11', '10', '1'))
    assert p.cash == D('100') and not p.positions and not p.events and not p.fills


def test_strict_point_in_time_refuses_before_snapshot_and_decision():
    snapshots = Mock()
    bt = BacktestEngine(None, None, snapshots)
    with pytest.raises(BacktestError, match='availability/revisions'):
        bt.run(None, BacktestConfig(require_point_in_time=True))
    snapshots.create.assert_not_called()


def test_reject_double_split_adjustment():
    svc = CorporateActionService(Mock())
    bar = Bar('X', '1d', '2025-01-01T00:00:00+00:00', 10, 10, 10, 10, 100,
              flags=('split_adjusted',))
    with pytest.raises(MarketDataError, match='already split-adjusted'):
        svc.adjust_prices([bar], instrument_id='X')


def test_unsupported_action_is_not_mislabeled_as_split():
    action = CorporateAction('X', ActionType.DELISTING, '2025-01-01T00:00:00+00:00', action_id='delist')
    actions = Mock()
    actions.list.return_value = [action]
    bt = BacktestEngine(None, None, None, actions=actions)
    with pytest.raises(BacktestError, match='unsupported corporate action'):
        bt._apply_actions(Portfolio(initial_cash=D('100')), 'X', '2025-01-02T00:00:00+00:00', set(), [])


@pytest.mark.parametrize('kind,kwargs', [
    ('split', {'ratio': float('nan')}),
    ('reverse_split', {'ratio': float('inf')}),
    ('dividend', {'amount': float('nan')}),
])
def test_nonfinite_action_terms_are_rejected_before_persistence(kind, kwargs):
    store = Mock()
    svc = CorporateActionService(store)
    with pytest.raises(MarketDataError):
        svc.record('X', kind, '2025-01-01T00:00:00+00:00', **kwargs)
    store.insert_action.assert_not_called()


def test_adjustment_rejects_wrong_instrument():
    svc = CorporateActionService(Mock())
    bar = Bar('Y', '1d', '2025-01-01T00:00:00+00:00', 10, 10, 10, 10, 100)
    with pytest.raises(MarketDataError, match='instrument'):
        svc.adjust_prices([bar], instrument_id='X')


def test_conflicting_actions_are_not_silently_discarded():
    actions = Mock()
    actions.list.return_value = [
        CorporateAction('X', ActionType.DIVIDEND, '2025-01-01T00:00:00+00:00', amount=1, action_id='a'),
        CorporateAction('X', ActionType.DIVIDEND, '2025-01-01T00:00:00+00:00', amount=2, action_id='b')]
    bt = BacktestEngine(None, None, None, actions=actions)
    with pytest.raises(BacktestError, match='ambiguous corporate actions'):
        bt._apply_actions(Portfolio(initial_cash=D('100')), 'X', '2025-01-02T00:00:00+00:00', set(), [])


def test_missing_effective_time_fails_closed():
    actions = Mock()
    actions.list.return_value = [CorporateAction('X', ActionType.DIVIDEND, '', amount=1, action_id='a')]
    bt = BacktestEngine(None, None, None, actions=actions)
    with pytest.raises(BacktestError, match='no effective time'):
        bt._apply_actions(Portfolio(initial_cash=D('100')), 'X', '2025-01-02T00:00:00+00:00', set(), [])
