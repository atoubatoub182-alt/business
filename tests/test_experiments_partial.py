"""Offline regression tests for the in-progress research services."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from phase3_utils import make_qstack, sample_bars, service
from omar_experiments.store import ExperimentStore
from omar_experiments.experiments import ExperimentService, ExperimentError
from omar_experiments.optimization import OptimizationService
from omar_experiments.walkforward import build_plan, validate_plan, Window, WalkForwardError
from omar_experiments.montecarlo import MonteCarloService
from omar_quant.errors import BoundsError

IID = 'equity:XNAS:NVDA'

@pytest.fixture
def experiments(tmp_path):
    engine, mods = make_qstack(tmp_path, ('data', 'finance', 'market', 'analysis', 'quant', 'backtest'))
    service(engine, 'market.bars').ingest(IID, sample_bars('NVDA', 90), interval='1d', provider_id='p1')
    store = ExperimentStore(mods['data'].repositories)
    store.ensure_schemas()
    yield ExperimentService(store, backtest=service(engine, 'backtest.engine'), strategies=service(engine, 'quant.strategies'), snapshots=service(engine, 'quant.snapshot'))
    engine.stop()

def create(svc):
    return svc.create(name='test', strategy_id='trend', template='trend_following', params={'fast': 5, 'slow': 20}, universe=[IID], start='2025-01-15T00:00:00+00:00', end='2025-04-01T00:00:00+00:00')

def test_persist_and_run(experiments):
    record = create(experiments)
    assert experiments.get(record.experiment_id).status == 'created'
    result = experiments.run(record.experiment_id)
    assert result.status == 'succeeded'
    assert experiments.get(record.experiment_id).result['equity_curve']
    assert experiments.reproduce(record.experiment_id)['identical']

def test_cancel_is_terminal(experiments):
    record = create(experiments)
    assert experiments.cancel(record.experiment_id) == 'cancelled'
    with pytest.raises(ExperimentError):
        experiments.run(record.experiment_id)

def test_grid_bound_precedes_materialization():
    opt = OptimizationService(None)
    with pytest.raises(BoundsError):
        opt.grid_search(template='x', universe=['x'], param_grid={str(i): list(range(40)) for i in range(20)}, start='a', end='b')

def test_windows_do_not_share_inclusive_boundary():
    plan = build_plan('2025-01-01T00:00:00+00:00', '2025-03-01T00:00:00+00:00', train_days=20, test_days=10)
    assert all(w.train_end < w.test_start for w in plan)
    with pytest.raises(WalkForwardError):
        validate_plan([Window(0, '2025-01-01', '2025-02-02', '2025-02-01', '2025-03-01')])

def test_monte_carlo_seeded():
    svc = MonteCarloService()
    args = dict(samples=10, seed=3, block_length=2)
    assert svc.bootstrap_returns([.01, -.02, .03, 0, .01], **args).to_dict() == svc.bootstrap_returns([.01, -.02, .03, 0, .01], **args).to_dict()


def test_persisted_result_config_hash_matches_final_record(experiments):
    record = experiments.run(create(experiments).experiment_id)
    assert record.result['config_hash'] == record.config_hash()
    assert experiments.get(record.experiment_id).result['config_hash'] == record.config_hash()


def test_strict_reproduction_rejects_incomplete_inputs_before_clone(experiments):
    record = experiments.run(create(experiments).experiment_id)
    before = len(experiments.list())
    with pytest.raises(ExperimentError, match='complete input manifest'):
        experiments.reproduce(record.experiment_id, require_complete=True)
    assert len(experiments.list()) == before


def test_experiment_forwards_strict_point_in_time_without_downgrade(experiments):
    record = experiments.create(name='strict', strategy_id='trend', template='trend_following', params={'fast': 5, 'slow': 20}, universe=[IID], start='2025-01-15T00:00:00+00:00', end='2025-04-01T00:00:00+00:00', sim_config={'require_point_in_time': True})
    with pytest.raises(ExperimentError, match='strict point-in-time'):
        experiments.run(record.experiment_id)
    assert experiments.get(record.experiment_id).status == 'failed'
