"""Versioned, explicitly incomplete manifests for observed simulation inputs.

This manifest identifies the bars and feature rows actually loaded, including
warm-up, plus the action records observed and configuration. It does not
establish point-in-time availability, corporate-action accounting correctness,
or capture every external input. It must not be used as proof of reproducibility.
"""
from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Mapping, Sequence


def _canonical(value: Any) -> bytes:
    def encode(item: Any) -> Any:
        if isinstance(item, Decimal):
            if not item.is_finite():
                raise ValueError("non-finite decimal in manifest")
            return str(item)
        raise TypeError(f"unsupported manifest value: {type(item).__name__}")
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False,
                      default=encode).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def build_input_manifest(*, bars: Mapping[str, Sequence[Any]],
                         feature_rows: Mapping[str, Sequence[Mapping[str, Any]]],
                         actions: Mapping[str, Sequence[Any]],
                         strategy: Mapping[str, Any],
                         config: Mapping[str, Any], warmup_start: str,
                         feature_definitions: Sequence[Mapping[str, Any]],
                         feature_version: str, software_version: str,
                         action_error: str = "") -> dict[str, Any]:
    """Summarize content observed at execution; never claim completeness."""
    bar_data = {instrument: [bar.as_dict() for bar in sorted(rows, key=lambda b: b.ts)]
                for instrument, rows in sorted(bars.items())}
    feature_data = {instrument: sorted((dict(row) for row in rows), key=lambda r: r['ts'])
                    for instrument, rows in sorted(feature_rows.items())}
    action_data = {instrument: sorted((a.as_dict() for a in rows),
                                      key=lambda a: (a['ex_date'], a['action_id']))
                   for instrument, rows in sorted(actions.items())}
    # A persisted snapshot identifier is a pointer, not an effective assumption.
    effective_config = dict(config)
    effective_config.pop('snapshot_id', None)
    components = {
        'raw_bars': _digest(bar_data),
        'feature_rows': _digest(feature_data),
        'corporate_actions': _digest(action_data),
        'strategy': _digest(strategy),
        'simulation_config': _digest(effective_config),
        'feature_definitions': _digest(list(feature_definitions)),
    }
    metadata = {'version': 'observed-inputs-v2', 'warmup_start': warmup_start,
                'feature_version': feature_version, 'software_version': software_version,
                'methodology': {
                    'price_convention': 'source convention unverified; feature rows raw; execution uses legacy split back-adjustment',
                    'corporate_action_time': 'effective ex-date only; announcement and revision availability unverified',
                    'accounting': 'legacy-simulation-portfolio-v1; decimal 8-place position rounding',
                    'currency_units': 'not verified for all inputs',
                    'calendar_version': 'unavailable',
                    'instrument_identity_version': 'unavailable',
                },
                'components': components}
    missing = [
        'historical publication and revision availability',
        'point-in-time instrument metadata and universe membership',
        'trading calendar content and external execution dependencies',
        'corporate-action announcement availability and accounting verification',
        'price-adjustment state, units and currency conversion inputs',
        'corporate-action revision history and source knowledge times',
        'complete effective input capture and atomicity',
    ]
    if action_error:
        missing.append('corporate action capture failed: ' + action_error)
    return {**metadata, 'observed_input_hash': _digest(metadata),
            'complete': False, 'missing_or_unverified': missing,
            'bar_count': sum(len(v) for v in bar_data.values()),
            'action_count': sum(len(v) for v in action_data.values())}


def attach_revision_trace(manifest: dict[str, Any], trace: Sequence[Mapping[str, Any]]) -> None:
    """Include observed as-of selections; never upgrade completeness."""
    manifest['version'] = 'observed-inputs-v3-revision-research'
    manifest['methodology'] = {
        **manifest['methodology'],
        'price_convention': 'caller asserted raw OHLCV; not independently verified',
        'corporate_action_time': 'source availability and local ingestion as-of bar time; effective time separate',
        'accounting': 'experimental raw-price split ledger; dividend and pending-order adjustments unsupported',
    }
    manifest['revision_trace'] = list(trace)
    manifest['components']['as_of_revision_trace'] = _digest(list(trace))
    manifest['observed_input_hash'] = _digest({
        'version': manifest['version'], 'warmup_start': manifest['warmup_start'],
        'feature_version': manifest['feature_version'],
        'software_version': manifest['software_version'],
        'methodology': manifest['methodology'], 'components': manifest['components'],
    })
