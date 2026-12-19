"""Deterministic mock providers for offline testing.

``MockProvider`` serves every capability with fixture data generated
from a fixed seed — no network, no randomness across runs. It records
every call so tests can assert request shapes, rate-limit behavior and
failure injection (``fail_times``, ``always_fail``).
"""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping, Sequence

from ..errors import (
    ProviderHttpError,
    ProviderRateLimitError,
    ProviderTransportError,
)
from ..types import (
    AssetClass,
    DataCategory,
    DataLatency,
    Frequency,
    ProviderResult,
    RawRecord,
    VerificationInfo,
)
from .base import (
    DataProvider,
    ProviderCapabilities,
    ProviderMetadata,
    ProviderConfiguration,
)

_UTC = timezone.utc


class MockProvider(DataProvider):
    """Fully-featured deterministic provider."""

    metadata = ProviderMetadata(
        provider_id="mock",
        name="Deterministic Mock Provider",
        version="1.0.0",
        description="Offline fixture provider for tests",
        capabilities=ProviderCapabilities(
            asset_classes=frozenset(AssetClass),
            data_categories=frozenset(DataCategory),
            intervals=frozenset({"1d", "1w", "1mo"}),
            historical=True,
            realtime=False,
            latency=DataLatency.EOD,
            update_frequency=Frequency.DAILY,
            supports_batch=True,
            supports_incremental=True,
        ),
        licensing="test fixture — not real market data",
        limitations=("synthetic deterministic values",),
        verification=VerificationInfo(
            docs_url="", docs_verified_on="", live_verified=False,
            live_note="offline fixture by design",
        ),
    )

    def __init__(
        self,
        config: ProviderConfiguration | None = None,
        *,
        http: Any = None,
        credentials: Any = None,
        seed: int = 42,
    ) -> None:
        super().__init__(config, http=http, credentials=credentials)
        self._seed = seed
        self.calls: list[dict[str, Any]] = []
        self.fail_times = 0            # fail the next N calls
        self.always_fail: Exception | None = None
        self._fail_error: Exception | None = None
        self.latency_ms = 1.0
        self._counter = itertools.count()

    # -- control -----------------------------------------------------------
    def fail_next(self, times: int = 1,
                  error: Exception | None = None) -> None:
        """Fail the next ``times`` calls with ``error``, then recover.

        ``always_fail`` (persistent) is separate and set directly.
        """
        self.fail_times = max(0, int(times))
        self._fail_error = error

    def _maybe_fail(self, op: str, **kwargs: Any) -> None:
        self.calls.append({"op": op, **kwargs})
        if self.always_fail is not None:
            raise self.always_fail
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self._fail_error or ProviderHttpError(
                "injected failure", status=500,
                context={"provider_id": self.provider_id, "op": op},
            )

    def _n(self) -> int:
        return next(self._counter)

    # -- capabilities ------------------------------------------------------
    def get_quotes(self, instruments: Sequence[Any]) -> ProviderResult:
        self._maybe_fail("get_quotes", count=len(instruments))
        recs = []
        base_ts = datetime(2026, 12, 19, 16, 0, tzinfo=_UTC)
        for i, inst in enumerate(instruments):
            iid = getattr(inst, "instrument_id", str(inst))
            price = Decimal(self._seed * 100 + i * 7 + 1000) / Decimal(100)
            recs.append(
                RawRecord(
                    payload={
                        "symbol": getattr(inst, "symbol", str(inst)),
                        "price": str(price),
                        "currency": getattr(inst, "quote_currency", None)
                        or "USD",
                        "ts": (base_ts + timedelta(seconds=self._n()))
                        .isoformat(),
                        "bid": str(price - Decimal("0.01")),
                        "ask": str(price + Decimal("0.01")),
                        "volume": str(1000 + i),
                        "latency": "delayed",
                    },
                    extracted={"instrument_id": iid},
                )
            )
        return self._result(recs, source_ref="mock://quotes")

    def get_ohlcv(
        self, instrument: Any, *, start: str, end: str, interval: str
    ) -> ProviderResult:
        self._maybe_fail("get_ohlcv", start=start, end=end,
                         interval=interval)
        iid = getattr(instrument, "instrument_id", str(instrument))
        start_dt = datetime.fromisoformat(start).replace(tzinfo=_UTC)
        end_dt = datetime.fromisoformat(end).replace(tzinfo=_UTC)
        recs: list[RawRecord] = []
        day = start_dt
        idx = 0
        while day <= end_dt and len(recs) < 400:
            close = Decimal(100000 + idx * 137 + self._seed) / Decimal(100)
            spread = Decimal("0.5")
            recs.append(
                RawRecord(
                    payload={
                        "date": day.date().isoformat(),
                        "open": str(close - spread),
                        "high": str(close + spread),
                        "low": str(close - spread * 2),
                        "close": str(close),
                        "volume": str(5000 + idx * 11),
                        "adjusted": True,
                    },
                    extracted={"instrument_id": iid},
                )
            )
            day += timedelta(days=1)
            idx += 1
        return self._result(recs, source_ref=f"mock://ohlcv/{iid}")

    def get_close_series(
        self, instrument: Any, *, start: str, end: str
    ) -> ProviderResult:
        self._maybe_fail("get_close_series", start=start, end=end)
        iid = getattr(instrument, "instrument_id", str(instrument))
        start_dt = datetime.fromisoformat(start).replace(tzinfo=_UTC)
        end_dt = datetime.fromisoformat(end).replace(tzinfo=_UTC)
        recs: list[RawRecord] = []
        day, idx = start_dt, 0
        while day <= end_dt and len(recs) < 400:
            rate = Decimal(10000 + idx * 13 + self._seed) / Decimal(10000)
            recs.append(
                RawRecord(
                    payload={
                        "date": day.date().isoformat(),
                        "rate": str(rate),
                    },
                    extracted={"instrument_id": iid},
                )
            )
            day += timedelta(days=1)
            idx += 1
        return self._result(recs, source_ref=f"mock://close/{iid}")

    def get_company_profile(self, instrument: Any) -> ProviderResult:
        self._maybe_fail("get_company_profile")
        iid = getattr(instrument, "instrument_id", str(instrument))
        return self._result(
            [RawRecord(payload={
                "name": "Mock Corp",
                "sector": "Technology",
                "industry": "Software",
                "country": "US",
                "currency": "USD",
                "description": "Deterministic test fixture",
                "cik": "0000320193",
                "business_activities": ["software", "services"],
                "revenue_segments": {"products": "60%", "services": "40%"},
            }, extracted={"instrument_id": iid})],
            source_ref="mock://profile",
        )

    def get_financial_statements(self, instrument: Any) -> ProviderResult:
        self._maybe_fail("get_financial_statements")
        iid = getattr(instrument, "instrument_id", str(instrument))
        return self._result(
            [
                RawRecord(payload={
                    "statement_type": "income",
                    "period_start": "2026-01-01",
                    "period_end": "2026-09-30",
                    "fiscal_period": "Q3",
                    "currency": "USD",
                    "scale": "millions",
                    "filed_at": "2026-10-25T16:00:00+00:00",
                    "filing_id": "0000320193-26-000123",
                    "line_items": {
                        "revenue": "42000.5",
                        "net_income": "10000.25",
                        "operating_income": None,   # not reported -> None
                    },
                }, extracted={"instrument_id": iid}),
                RawRecord(payload={
                    "statement_type": "balance",
                    "period_start": None,
                    "period_end": "2026-09-30",
                    "fiscal_period": "Q3",
                    "currency": "USD",
                    "scale": "millions",
                    "filed_at": "2026-10-25T16:00:00+00:00",
                    "filing_id": "0000320193-26-000123",
                    "line_items": {
                        "total_assets": "352000",
                        "total_debt": "106000",
                        "cash_and_equivalents": "62000",
                    },
                }, extracted={"instrument_id": iid}),
            ],
            source_ref="mock://statements",
        )

    def get_news(self, query: Mapping[str, Any]) -> ProviderResult:
        self._maybe_fail("get_news", query=dict(query))
        recs = [
            RawRecord(payload={
                "headline": "Mock Corp beats earnings estimates",
                "url": "https://example.invalid/articles/mock-earnings",
                "publisher": "Mock Wire",
                "published_at": "2026-12-19T09:30:00+00:00",
                "retrieved_at": "2026-12-19T09:31:00+00:00",
                "excerpt": "Quarterly revenue exceeded consensus.",
                "language": "en",
                "topics": ["earnings"],
                "event_classes": ["earnings"],
                "related_instruments": ["equity:NASDAQ:MOCK"],
                "source_reliability": "fixture",
                "guid": "mock-news-1",
            }),
            RawRecord(payload={
                "headline": "Central bank holds rates steady",
                "url": "https://example.invalid/articles/mock-rates",
                "publisher": "Mock Wire",
                "published_at": "2026-12-18T14:00:00+00:00",
                "retrieved_at": "2026-12-19T09:31:00+00:00",
                "excerpt": "Policy rate unchanged at 4.25%.",
                "language": "en",
                "topics": ["monetary-policy"],
                "event_classes": ["monetary_policy"],
                "related_instruments": [],
                "source_reliability": "fixture",
                "guid": "mock-news-2",
            }),
        ]
        return self._result(recs, source_ref="mock://news")

    def get_macro_series(
        self, indicator: str, *, geography: str, start: str, end: str
    ) -> ProviderResult:
        self._maybe_fail("get_macro_series", indicator=indicator)
        recs = [
            RawRecord(payload={
                "series_id": f"{geography}.{indicator}",
                "period": "2026-Q3",
                "value": "3.2",
                "observation_date": "2026-09-30",
                "release_date": "2026-10-15",
                "units": "percent",
                "frequency": "quarterly",
                "geography": geography,
                "source": "fixture",
            }),
            RawRecord(payload={
                "series_id": f"{geography}.{indicator}",
                "period": "2026-Q2",
                "value": None,                # missing -> stays None
                "observation_date": "2026-06-30",
                "release_date": "2026-07-15",
                "units": "percent",
                "frequency": "quarterly",
                "geography": geography,
                "source": "fixture",
            }),
        ]
        return self._result(recs, source_ref=f"mock://macro/{indicator}")

    def get_economic_calendar(
        self, *, start: str, end: str, geography: str = ""
    ) -> ProviderResult:
        self._maybe_fail("get_economic_calendar")
        return self._result(
            [RawRecord(payload={
                "title": "CPI release",
                "scheduled_at": "2026-12-20T13:30:00+00:00",
                "category": "inflation",
                "geography": geography or "US",
                "importance": "high",
                "event_id": "mock-cal-1",
            })],
            source_ref="mock://calendar",
        )

    def get_filings(self, instrument: Any) -> ProviderResult:
        self._maybe_fail("get_filings")
        iid = getattr(instrument, "instrument_id", str(instrument))
        return self._result(
            [RawRecord(payload={
                "cik": "0000320193",
                "form_type": "10-Q",
                "accession": "0000320193-26-000123",
                "filed_at": "2026-10-25T16:00:00+00:00",
                "title": "Quarterly report",
                "url": "https://example.invalid/edgar/mock",
            }, extracted={"instrument_id": iid})],
            source_ref="mock://filings",
        )

    def get_shariah_inputs(self, instrument: Any) -> ProviderResult:
        self._maybe_fail("get_shariah_inputs")
        iid = getattr(instrument, "instrument_id", str(instrument))
        return self._result(
            [RawRecord(payload={
                "total_debt": "106000000000",
                "cash_and_equivalents": "62000000000",
                "total_assets": "352000000000",
                "business_activities": ["software", "services"],
                "revenue_segments": {"products": 0.6, "services": 0.4},
            }, extracted={"instrument_id": iid})],
            source_ref="mock://shariah",
        )

    def _result(self, records: Sequence[RawRecord],
                *, source_ref: str) -> ProviderResult:
        self.record_success(latency_ms=self.latency_ms)
        return self._result_no_status(records, source_ref=source_ref)

    def _result_no_status(self, records: Sequence[RawRecord],
                          *, source_ref: str) -> ProviderResult:
        from ..types import SourceMeta

        return ProviderResult(
            records=tuple(records),
            source=SourceMeta(
                provider_id=self.provider_id,
                source_ref=source_ref,
                retrieved_at=datetime.now(_UTC).isoformat(),
                latency_ms=self.latency_ms,
                data_latency=DataLatency.EOD,
                attribution="synthetic fixture",
            ),
        )


class FailingProvider(MockProvider):
    """Always fails — used for failure-isolation tests."""

    metadata = ProviderMetadata(
        provider_id="mock-failing",
        name="Always-Failing Mock",
        capabilities=MockProvider.metadata.capabilities,
        licensing="test fixture",
        verification=VerificationInfo(live_note="fails by design"),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.always_fail = ProviderTransportError(
            "injected transport failure",
            context={"provider_id": "mock-failing"},
        )


class RateLimitedProvider(MockProvider):
    """Raises 429 for the first N calls — rate-limit tests."""

    metadata = ProviderMetadata(
        provider_id="mock-throttled",
        name="Rate-Limited Mock",
        capabilities=MockProvider.metadata.capabilities,
        licensing="test fixture",
        verification=VerificationInfo(live_note="throttles by design"),
    )

    def __init__(self, *args: Any, throttle_times: int = 1,
                 **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.throttle_times = throttle_times

    def get_quotes(self, instruments: Sequence[Any]) -> ProviderResult:
        if self.throttle_times > 0:
            self.throttle_times -= 1
            self.calls.append({"op": "get_quotes", "throttled": True})
            raise ProviderRateLimitError(
                "throttled", status=429, retry_after=0.01,
                context={"provider_id": self.provider_id},
            )
        return super().get_quotes(instruments)


__all__ = ["MockProvider", "FailingProvider", "RateLimitedProvider"]
