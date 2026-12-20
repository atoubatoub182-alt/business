"""Integration of revision queries with experimental raw-price research.

These tests do not establish strict point-in-time or complete reproducibility.
"""
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from phase3_utils import make_qstack, service
from omar_backtest import BacktestConfig, BacktestError, ExecutionConfig
from omar_quant import StrategySpec

IID = 'equity:XNAS:NVDA'

@pytest.fixture
def env(tmp_path):
    engine, _ = make_qstack(tmp_path, ('data', 'finance', 'market', 'analysis', 'quant', 'backtest'))
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
    days = [(start + timedelta(days=i)).isoformat(timespec='seconds') for i in range(7)]
    rows = []
    for i, ts in enumerate(days):
        price = 100 if i < 4 else 50
        rows.append({'ts': ts, 'open': price, 'high': price, 'low': price, 'close': price, 'volume': 1000000})
    service(engine, 'market.bars').ingest(IID, rows, interval='1d', provider_id='p1', currency='USD')
    strategy = StrategySpec(strategy_id='s.test', name='hold', version='1', universe=(IID,),
        required_inputs=('open', 'high', 'low', 'close', 'volume'), entry_expr='close > 0',
        exit_expr='close < 0', sizing='fixed_quantity', sizing_params={'quantity': '10'})
    cfg = BacktestConfig(instruments=(IID,), start=days[0], end=days[-1],
        corporate_action_method='revision_raw_research', price_convention='caller_asserted_raw_ohlcv',
        execution=ExecutionConfig(slippage_bps=D('0'), spread_bps=D('0'), fee_bps=D('0')))
    yield engine, days, strategy, cfg
    engine.stop()


def record_split(engine, days, *, provider='provider', event='split', available=2, effective=4, ratio=2):
    return service(engine, 'market.actions').record_revision(
        instrument_id=IID, provider_id=provider, event_id=event, source_ref='fixture',
        revision_number=1, action_type='split', ratio=ratio,
        published_at=days[available], available_at=days[available], effective_at=days[effective])


def test_future_split_does_not_change_earlier_trades_and_applies_once(env):
    engine, days, strategy, cfg = env
    bt = service(engine, 'backtest.engine')
    before = bt.run(strategy, cfg)
    revision = record_split(engine, days)
    after = bt.run(strategy, cfg)
    assert after.status == 'unevaluable'  # explicitly research-only
    assert before.trades == after.trades
    assert before.equity_curve[:4] == after.equity_curve[:4]
    assert D(after.trades[0]['price']) == D('100')
    assert D(after.final_portfolio['positions'][IID]['quantity']) == 20
    assert D(after.equity_curve[-1][1]) == D('100000')
    trace = after.snapshot['input_manifest']['revision_trace']
    assert trace[0]['selected'] == []
    assert trace[2]['selected'][0]['decision'] == 'not_yet_effective'
    assert trace[4]['selected'][0]['decision'] == 'applied_split'
    assert trace[4]['selected'][0]['revision']['revision_id'] == revision.revision_id
    assert before.snapshot['input_manifest']['observed_input_hash'] != after.snapshot['input_manifest']['observed_input_hash']
    assert after.snapshot['input_manifest']['complete'] is False
    assert service(engine, 'backtest.engine').get_run(after.run_id)['snapshot']['input_manifest']['revision_trace'] == trace


def test_conflicting_sources_abstain(env):
    engine, days, strategy, cfg = env
    record_split(engine, days, provider='a', event='a', ratio=2)
    record_split(engine, days, provider='b', event='b', ratio=3)
    with pytest.raises(BacktestError, match='ambiguous action sources'):
        service(engine, 'backtest.engine').run(strategy, cfg)


def test_late_available_split_abstains(env):
    engine, days, strategy, cfg = env
    record_split(engine, days, available=5, effective=4)
    with pytest.raises(BacktestError, match='not known by effective time'):
        service(engine, 'backtest.engine').run(strategy, cfg)


def test_dividend_requires_unavailable_payment_terms(env):
    engine, days, strategy, cfg = env
    service(engine, 'market.actions').record_revision(instrument_id=IID, provider_id='p', event_id='div',
        source_ref='fixture', revision_number=1, action_type='dividend', amount=1, currency='USD',
        published_at=days[2], available_at=days[2], effective_at=days[4])
    with pytest.raises(BacktestError, match='does not support dividend'):
        service(engine, 'backtest.engine').run(strategy, cfg)


def test_missing_price_declaration_is_rejected(env):
    engine, _, strategy, cfg = env
    cfg.price_convention = 'undeclared'
    with pytest.raises(BacktestError, match='caller_asserted_raw_ohlcv'):
        service(engine, 'backtest.engine').run(strategy, cfg)


def test_correction_after_application_fails_instead_of_rewriting_past(env):
    engine, days, strategy, cfg = env
    record_split(engine, days)
    service(engine, 'market.actions').record_revision(
        instrument_id=IID, provider_id='provider', event_id='split', source_ref='correction',
        revision_number=2, action_type='split', ratio=3,
        published_at=days[5], available_at=days[5], effective_at=days[4])
    with pytest.raises(BacktestError, match='changed after application'):
        service(engine, 'backtest.engine').run(strategy, cfg)


def test_pending_order_spanning_split_is_rejected(env):
    engine, days, strategy, cfg = env
    record_split(engine, days, available=0, effective=1)
    with pytest.raises(BacktestError, match='pending order crosses split'):
        service(engine, 'backtest.engine').run(strategy, cfg)


def test_feature_rows_use_supplied_raw_bars_without_refetch_or_cache(env):
    from omar_quant import FeatureDef
    engine, days, _, _ = env
    bars = service(engine, 'market.bars').get_range(IID, interval='1d', start=days[0], end=days[-1], ascending=True)
    features = service(engine, 'quant.features')
    definition = FeatureDef(name='sma2', kind='sma', params={'series': 'close', 'window': 2})
    before_cache = features.cache_stats()['entries']
    rows = features.rows_from_bars(IID, bars, [definition])
    assert rows[3]['close'] == D('100') and rows[3]['sma2'] == D('100')
    assert rows[4]['close'] == D('50') and rows[4]['sma2'] == D('75')
    assert features.cache_stats()['entries'] == before_cache
    # Mutation of future observations cannot affect earlier feature rows.
    changed = features.rows_from_bars(IID, bars[:4], [definition])
    assert rows[:4] == changed


def test_optimizer_does_not_rank_unevaluable_research_results():
    from types import SimpleNamespace
    from omar_experiments.optimization import OptimizationService
    class FakeExperiments:
        def create(self, **kwargs):
            return SimpleNamespace(experiment_id='e1')
        def run(self, experiment_id):
            return SimpleNamespace(experiment_id=experiment_id,
                result={'status': 'unevaluable', 'metrics': {'sharpe': {'value': 99}}})
        def snooping_report(self, strategy_id):
            return {'experiment_count': 1}
    out = OptimizationService(FakeExperiments()).grid_search(template='x', universe=[IID],
        param_grid={'n': [1]}, start='2025-01-01', end='2025-02-01')
    assert out.best is None
    assert out.rows[0]['metric'] is None
    assert out.rows[0]['unevaluable'] == 'backtest result is unevaluable'


def test_experiment_persists_trace_and_reports_incomplete_replay(env):
    from omar_experiments.store import ExperimentStore
    from omar_experiments.experiments import ExperimentService, ExperimentError
    engine, days, _, _ = env
    record_split(engine, days)
    experiments = ExperimentService(ExperimentStore(service(engine, 'data.repository')),
        backtest=service(engine, 'backtest.engine'), strategies=service(engine, 'quant.strategies'),
        snapshots=service(engine, 'quant.snapshot'))
    rec = experiments.create(name='revision research', strategy_id='trend', template='trend_following',
        params={'fast': 2, 'slow': 3}, universe=[IID], start=days[0], end=days[-1],
        sim_config={'corporate_action_method': 'revision_raw_research',
                    'price_convention': 'caller_asserted_raw_ohlcv'})
    completed = experiments.run(rec.experiment_id)
    assert completed.result['status'] == 'unevaluable'
    assert completed.result['snapshot']['input_manifest']['revision_trace']
    replay = experiments.reproduce(rec.experiment_id)
    assert replay['observed_inputs_match'] and not replay['full_input_reproducibility_verified']
    with pytest.raises(ExperimentError, match='complete input manifest'):
        experiments.reproduce(rec.experiment_id, require_complete=True)


def test_correction_before_effective_time_is_selected_without_backdating(env):
    engine, days, strategy, cfg = env
    first = record_split(engine, days, available=1, effective=4, ratio=2)
    second = service(engine, 'market.actions').record_revision(
        instrument_id=IID, provider_id='provider', event_id='split', source_ref='correction',
        revision_number=2, action_type='split', ratio=3,
        published_at=days[3], available_at=days[3], effective_at=days[4])
    result = service(engine, 'backtest.engine').run(strategy, cfg)
    trace = result.snapshot['input_manifest']['revision_trace']
    assert trace[2]['selected'][0]['revision']['revision_id'] == first.revision_id
    assert trace[3]['selected'][0]['revision']['revision_id'] == second.revision_id
    assert D(result.final_portfolio['positions'][IID]['quantity']) == 30


def test_reverse_split_accounting_in_actual_backtest(env):
    engine, days, _, _ = env
    iid = 'equity:XNAS:AAPL'
    bars = []
    for i, ts in enumerate(days):
        price = 100 if i < 4 else 200
        bars.append({'ts': ts, 'open': price, 'high': price, 'low': price,
                     'close': price, 'volume': 1000000})
    service(engine, 'market.bars').ingest(iid, bars, interval='1d', provider_id='p1', currency='USD')
    service(engine, 'market.actions').record_revision(instrument_id=iid, provider_id='p', event_id='reverse',
        source_ref='fixture', revision_number=1, action_type='reverse_split', ratio=0.5,
        published_at=days[2], available_at=days[2], effective_at=days[4])
    strategy = StrategySpec(strategy_id='reverse', name='hold', version='1', universe=(iid,),
        required_inputs=('open', 'high', 'low', 'close', 'volume'), entry_expr='close > 0',
        exit_expr='close < 0', sizing='fixed_quantity', sizing_params={'quantity': '10'})
    cfg = BacktestConfig(instruments=(iid,), start=days[0], end=days[-1],
        corporate_action_method='revision_raw_research', price_convention='caller_asserted_raw_ohlcv',
        execution=ExecutionConfig(slippage_bps=D('0'), spread_bps=D('0'), fee_bps=D('0')))
    result = service(engine, 'backtest.engine').run(strategy, cfg)
    position = result.final_portfolio['positions'][iid]
    assert D(position['quantity']) == 5
    assert D(position['avg_price']) == 200
    assert D(result.equity_curve[-1][1]) == 100000


def test_legacy_mode_cannot_claim_raw_price_convention(env):
    engine, _, strategy, cfg = env
    cfg.corporate_action_method = 'legacy_adjusted'
    with pytest.raises(BacktestError, match='cannot assert a raw'):
        service(engine, 'backtest.engine').run(strategy, cfg)
