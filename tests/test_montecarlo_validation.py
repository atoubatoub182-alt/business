"""Independent and adversarial checks for bounded scenario calculations."""
import math
import pytest
from omar_experiments.montecarlo import MonteCarloService, MonteCarloError


def test_constant_returns_have_independent_expected_terminal_value():
    result = MonteCarloService().bootstrap_returns([0.01] * 5, samples=8, block_length=2, initial_equity=100)
    assert result.statistics['terminal_mean'] == pytest.approx(100 * (1.01 ** 5))
    assert result.statistics['mdd_worst'] == 0


@pytest.mark.parametrize('returns', [[math.nan] * 5, [-1.1] * 5, [1e308] * 5])
def test_invalid_and_overflow_returns_rejected(returns):
    with pytest.raises(MonteCarloError):
        MonteCarloService().bootstrap_returns(returns, samples=2, block_length=1)


@pytest.mark.parametrize('curve', [[0, 1, 2, 3, 4], [1, 2, math.inf, 4, 5], [1, -1, 2, 3, 4]])
def test_invalid_equity_never_silently_skipped(curve):
    with pytest.raises(MonteCarloError):
        MonteCarloService().scenario_perturb(curve, samples=2)


def test_shock_requires_valid_paired_arguments():
    with pytest.raises(MonteCarloError):
        MonteCarloService().scenario_perturb([100] * 5, shock_return=-0.2, samples=2)
    with pytest.raises(MonteCarloError):
        MonteCarloService().scenario_perturb([100] * 5, shock_return=-0.2, shock_at=5, samples=2)


def test_cost_sensitivity_independent_expected_result():
    rows = MonteCarloService().cost_sensitivity([100, 110, 121], cost_bps_grid=[0, 100])['rows']
    assert rows[0]['terminal_equity'] == pytest.approx(121)
    assert rows[1]['terminal_equity'] == pytest.approx(100 * 1.09 * 1.09)


def test_extreme_stress_does_not_produce_negative_simulated_equity():
    with pytest.raises(MonteCarloError):
        MonteCarloService().cost_sensitivity([100, 50], cost_bps_grid=[6000])
