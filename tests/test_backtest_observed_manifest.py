"""Observed-input identity is useful but is not proof of reproducibility."""
from dataclasses import replace
from omar_backtest.manifest import build_input_manifest
from omar_market.types import Bar, CorporateAction, ActionType


def build(*, warmup_close=10.0, action_ratio=2.0, fee='1', param=5):
    warmup = Bar('a', '1d', '2025-01-01T00:00:00+00:00', 10, 11, 9,
                 warmup_close, 100, provider_id='source')
    current = replace(warmup, ts='2025-01-02T00:00:00+00:00')
    action = CorporateAction('a', ActionType.SPLIT, '2025-01-02T00:00:00+00:00',
                             ratio=action_ratio, action_id='action')
    return build_input_manifest(
        bars={'a': [warmup, current]}, feature_rows={'a': [{'ts': current.ts, 'close': 10}]},
        actions={'a': [action]}, strategy={'fast': param},
        config={'execution': {'fee_bps': fee}}, warmup_start=warmup.ts,
        feature_definitions=[], feature_version='1', software_version='1')


def test_manifest_identifies_warmup_and_actions_and_assumptions():
    base = build()
    assert base == build()
    for changed in (build(warmup_close=10.1), build(action_ratio=3),
                    build(fee='2'), build(param=6)):
        assert changed['observed_input_hash'] != base['observed_input_hash']
    assert base['complete'] is False
    assert base['missing_or_unverified']


def test_action_capture_failure_is_explicit():
    result = build_input_manifest(bars={}, feature_rows={}, actions={}, strategy={},
        config={}, warmup_start='', feature_definitions=[], feature_version='1',
        software_version='1', action_error='unavailable')
    assert any('capture failed' in s for s in result['missing_or_unverified'])
