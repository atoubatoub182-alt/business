"""Offline smoke benchmark for the *unevaluable* revision research path.

Run from the repository root: PYTHONPATH=tests:. python examples/revision_raw_benchmark.py
Synthetic future-dated observations allow real local ingestion to precede the
simulated timestamps. This is not market data or a correctness certification.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import platform
import statistics
import tempfile
import time

from phase3_utils import make_qstack, service
from omar_backtest import BacktestConfig, ExecutionConfig
from omar_quant import StrategySpec


def main():
    with tempfile.TemporaryDirectory() as directory:
        engine, _ = make_qstack(Path(directory), ('data', 'finance', 'market', 'analysis', 'quant', 'backtest'))
        try:
            iid = 'equity:XNAS:NVDA'
            start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0)
            dates = [(start + timedelta(days=i)).isoformat(timespec='seconds') for i in range(50)]
            bars = []
            for i, ts in enumerate(dates):
                price = 100 if i < 25 else 50
                bars.append({'ts': ts, 'open': price, 'high': price, 'low': price, 'close': price, 'volume': 1000000})
            service(engine, 'market.bars').ingest(iid, bars, interval='1d', provider_id='benchmark', currency='USD')
            service(engine, 'market.actions').record_revision(instrument_id=iid, provider_id='benchmark',
                event_id='split', source_ref='fixture', revision_number=1, action_type='split', ratio=2,
                published_at=dates[10], available_at=dates[10], effective_at=dates[25])
            strategy = StrategySpec(strategy_id='benchmark', name='hold', version='1', universe=(iid,),
                required_inputs=('open', 'high', 'low', 'close', 'volume'), entry_expr='close > 0',
                exit_expr='close < 0', sizing='fixed_quantity', sizing_params={'quantity': '10'})
            config = BacktestConfig(instruments=(iid,), start=dates[0], end=dates[-1],
                corporate_action_method='revision_raw_research', price_convention='caller_asserted_raw_ohlcv',
                execution=ExecutionConfig(slippage_bps=Decimal(0), spread_bps=Decimal(0), fee_bps=Decimal(0)))
            backtest = service(engine, 'backtest.engine')
            backtest.run(strategy, config)  # warm-up
            elapsed = []
            for _ in range(5):
                start_time = time.perf_counter()
                result = backtest.run(strategy, config)
                elapsed.append(time.perf_counter() - start_time)
            print('Python:', platform.python_version(), 'Platform:', platform.platform())
            print('Processor:', platform.processor() or 'not reported', 'Memory: not measured')
            print('Fixture: 50 daily synthetic bars, 1 instrument, 1 revision; one warm-up, five runs')
            print('Seconds:', ', '.join(f'{value:.6f}' for value in elapsed))
            print('Mean:', f'{statistics.mean(elapsed):.6f}', 'Status:', result.status)
        finally:
            engine.stop()


if __name__ == '__main__':
    main()
