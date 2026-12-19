"""Frankfurter — free FX reference rates (docs-verified 2026-12-19).

Docs: https://frankfurter.dev/  — "You don't need an API key."
API:  https://api.frankfurter.dev/v2/rates[?base&quotes&date&from&to]
Response: JSON list of {date, base, quote, rate}.

Reference rates are published once/few times a day by central banks —
latency is EOD/delayed, never labeled real-time. Open-source project;
rates derived from official central-bank sources (attribution kept).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ..errors import ProviderProtocolError
from ..types import (
    AssetClass,
    DataCategory,
    DataLatency,
    Frequency,
    ProviderResult,
    RawRecord,
    RateLimitSpec,
    VerificationInfo,
)
from .base import (
    DataProvider,
    ProviderCapabilities,
    ProviderConfiguration,
    ProviderMetadata,
    classify_http_status,
)

DEFAULT_BASE_URL = "https://api.frankfurter.dev"


class FrankfurterProvider(DataProvider):
    metadata = ProviderMetadata(
        provider_id="frankfurter",
        name="Frankfurter",
        version="2.0",
        description=(
            "Free exchange-rate API: 219 currencies, daily history "
            "since 1948, no API key"
        ),
        capabilities=ProviderCapabilities(
            asset_classes=frozenset({AssetClass.FX}),
            data_categories=frozenset({
                DataCategory.MARKET_DATA, DataCategory.MACRO,
            }),
            intervals=frozenset({"1d"}),
            historical=True,
            realtime=False,
            latency=DataLatency.EOD,
            update_frequency=Frequency.DAILY,
            supports_batch=True,
            supports_incremental=True,
        ),
        auth_env_var="",
        rate_limit=RateLimitSpec(
            requests=5, per_seconds=1.0, daily_limit=1_000,
            concurrency=2, documented=False,
            note="provider publishes no numeric limit; conservative default",
        ),
        licensing=(
            "Open-source project (github.com/lineofflight/frankfurter); "
            "rates from central banks — attribution retained"
        ),
        limitations=(
            "reference rates only (published 1x/few times daily)",
            "no intraday ticks, no bid/ask",
            "close-only series (no OHLC at source)",
        ),
        verification=VerificationInfo(
            docs_url="https://frankfurter.dev/",
            docs_verified_on="2026-12-19",
            live_verified=False,
            live_note=(
                "docs verified via fetch; runtime sandbox has no egress "
                "to api.frankfurter.dev — live calls untested here"
            ),
        ),
        homepage="https://frankfurter.dev/",
    )

    def __init__(
        self,
        config: ProviderConfiguration | None = None,
        *,
        http: Any = None,
        credentials: Any = None,
    ) -> None:
        super().__init__(config, http=http, credentials=credentials)
        if self._http is not None and not self._http.base_url:
            self._http.base_url = (
                config.base_url if config and config.base_url
                else DEFAULT_BASE_URL
            )

    # -- market data -------------------------------------------------------
    def get_quotes(self, instruments: Sequence[Any]) -> ProviderResult:
        """Latest rate per requested pair -> close-only quote records."""
        self.require_configured()
        pairs: list[tuple[Any, str, str]] = []
        for inst in instruments:
            base = getattr(inst, "base_currency", "") or "EUR"
            quote = getattr(inst, "quote_currency", "") or "USD"
            pairs.append((inst, base.upper(), quote.upper()))
        if not pairs:
            raise ProviderProtocolError("no instruments supplied")
        # one request for the base with quote filter
        bases = {b for _, b, _ in pairs}
        if len(bases) > 1:
            # batch per base (bounded by caller's rate limiter)
            records: list[RawRecord] = []
            for base in bases:
                records.extend(self._fetch_quotes(base, pairs))
        else:
            records = self._fetch_quotes(next(iter(bases)), pairs)
        return self._wrap(records, source_ref="frankfurter://rates")

    def _fetch_quotes(
        self, base: str, pairs: Sequence[tuple[Any, str, str]]
    ) -> list[RawRecord]:
        wanted = sorted({q for _, b, q in pairs if b == base})
        resp = self.http.get(
            "/v2/rates",
            {"base": base, "quotes": ",".join(wanted)},
        )
        classify_http_status(resp, provider_id=self.provider_id,
                             url=self.http.build_url("/v2/rates"))
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderProtocolError(
                "frankfurter returned invalid JSON",
                context={"provider_id": self.provider_id},
            ) from exc
        if not isinstance(data, list):
            raise ProviderProtocolError(
                "frankfurter response is not a list",
                context={"provider_id": self.provider_id,
                         "type": type(data).__name__},
            )
        out: list[RawRecord] = []
        for item in data:
            if not isinstance(item, Mapping):
                continue
            out.append(RawRecord(payload=dict(item)))
        return out

    def get_close_series(
        self, instrument: Any, *, start: str, end: str
    ) -> ProviderResult:
        self.require_configured()
        base = (getattr(instrument, "base_currency", "") or "EUR").upper()
        quote = (getattr(instrument, "quote_currency", "") or "USD").upper()
        resp = self.http.get(
            "/v2/rates", {"base": base, "quotes": quote,
                          "from": start, "to": end},
        )
        url = self.http.build_url(
            "/v2/rates",
            {"base": base, "quotes": quote, "from": start, "to": end},
        )
        classify_http_status(resp, provider_id=self.provider_id, url=url)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderProtocolError(
                "frankfurter returned invalid JSON",
                context={"provider_id": self.provider_id},
            ) from exc
        if not isinstance(data, list):
            raise ProviderProtocolError(
                "frankfurter series response is not a list",
                context={"provider_id": self.provider_id},
            )
        recs = [RawRecord(payload=dict(i)) for i in data
                if isinstance(i, Mapping)]
        return self._wrap(recs, source_ref=f"frankfurter://series/{base}{quote}")

    def _wrap(self, records: Sequence[RawRecord],
              *, source_ref: str) -> ProviderResult:
        self.record_success()
        return self._result_no_status_http(records, source_ref=source_ref)

    def _result_no_status_http(self, records: Sequence[RawRecord],
                               *, source_ref: str) -> ProviderResult:
        from ..types import SourceMeta

        return ProviderResult(
            records=tuple(records),
            source=SourceMeta(
                provider_id=self.provider_id,
                source_ref=source_ref,
                retrieved_at=datetime.now(timezone.utc).isoformat(),
                data_latency=DataLatency.EOD,
                attribution="Frankfurter / central-bank reference rates",
            ),
        )


# provider methods that need raw-payload mapping live in normalization;
# frankfurter payloads: {date, base, quote, rate}
FRANKFURTER_QUOTE_SPECS = None  # documented in docs/acquisition/market-data.md

__all__ = ["FrankfurterProvider", "DEFAULT_BASE_URL"]
