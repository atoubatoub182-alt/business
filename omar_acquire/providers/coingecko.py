"""CoinGecko — crypto market data (docs-verified 2026-12-19).

Docs: https://www.coingecko.com/en/api + https://docs.coingecko.com/
API:  https://api.coingecko.com/api/v3/...
Free public API ("Get started for free, no credit card required");
optional demo/pro API keys raise limits (env-configured, header-based).
Coin ids are slugs ("bitcoin"), NOT ticker symbols — mapped through
the instrument registry's provider_symbols.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ..errors import ProviderProtocolError
from ..types import (
    AssetClass,
    AuthRequirement,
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

DEFAULT_BASE_URL = "https://api.coingecko.com"


class CoinGeckoProvider(DataProvider):
    metadata = ProviderMetadata(
        provider_id="coingecko",
        name="CoinGecko",
        version="v3",
        description="Crypto prices, market data and metadata",
        capabilities=ProviderCapabilities(
            asset_classes=frozenset({AssetClass.CRYPTO}),
            data_categories=frozenset({DataCategory.MARKET_DATA}),
            intervals=frozenset({"1d"}),
            historical=True,
            realtime=False,
            latency=DataLatency.DELAYED,
            update_frequency=Frequency.DAILY,
            supports_batch=True,
            supports_incremental=True,
        ),
        auth=AuthRequirement.ENV_KEY,
        auth_env_var="COINGECKO_API_KEY",
        rate_limit=RateLimitSpec(
            requests=5, per_seconds=6.0, daily_limit=500,
            concurrency=1, documented=False,
            note=(
                "public demo API is rate-limited by the provider; "
                "exact numeric limit NOT verified — conservative default"
            ),
        ),
        licensing=(
            "Free public API for non-commercial use; see CoinGecko API "
            "terms — attribution required"
        ),
        limitations=(
            "free public tier rate-limited (limits not numerically "
            "verified here)",
            "close-only market_chart series (no OHLCV at this tier path)",
            "requires coin slug via provider_symbols (not raw ticker)",
        ),
        verification=VerificationInfo(
            docs_url="https://www.coingecko.com/en/api",
            docs_verified_on="2026-12-19",
            live_verified=False,
            live_note=(
                "docs verified via fetch; sandbox has no egress to "
                "api.coingecko.com — live calls untested here"
            ),
        ),
        homepage="https://www.coingecko.com/en/api",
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

    def _headers(self) -> dict[str, str]:
        env = self.config.api_key_env or self.metadata.auth_env_var
        key = self._credentials.get(env) if env else ""
        return {"x-cg-demo-api-key": key} if key else {}

    @staticmethod
    def _coin_id(instrument: Any) -> str:
        """Coin slug from provider_symbols, else raw symbol lowered."""
        ps = getattr(instrument, "provider_symbols", {}) or {}
        slug = ps.get("coingecko") or getattr(instrument, "symbol", "")
        if not slug:
            raise ProviderProtocolError(
                "instrument has no coingecko mapping",
                context={"instrument_id":
                         getattr(instrument, "instrument_id", "?")},
            )
        return str(slug).lower()

    def get_quotes(self, instruments: Sequence[Any]) -> ProviderResult:
        self.require_configured()
        ids = ",".join(self._coin_id(i) for i in instruments)
        params = {"ids": ids, "vs_currency": "usd"}
        resp = self.http.get("/api/v3/coins/markets", params,
                             headers=self._headers())
        url = self.http.build_url("/api/v3/coins/markets", params)
        classify_http_status(resp, provider_id=self.provider_id, url=url)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderProtocolError(
                "coingecko returned invalid JSON",
                context={"provider_id": self.provider_id},
            ) from exc
        if not isinstance(data, list):
            raise ProviderProtocolError(
                "coingecko markets response is not a list",
                context={"provider_id": self.provider_id},
            )
        recs = [RawRecord(payload=dict(item)) for item in data
                if isinstance(item, Mapping)]
        self.record_success()
        return self._wrap(recs, source_ref="coingecko://markets")

    def get_close_series(
        self, instrument: Any, *, start: str, end: str
    ) -> ProviderResult:
        self.require_configured()
        coin = self._coin_id(instrument)
        # days between start/end for market_chart range mode
        s = datetime.fromisoformat(start)
        e = datetime.fromisoformat(end)
        days = max(1, (e - s).days)
        params = {"vs_currency": "usd", "days": str(days)}
        path = f"/api/v3/coins/{coin}/market_chart"
        resp = self.http.get(path, params, headers=self._headers())
        url = self.http.build_url(path, params)
        classify_http_status(resp, provider_id=self.provider_id, url=url)
        try:
            data = resp.json()
            prices = data.get("prices")
        except ValueError as exc:
            raise ProviderProtocolError(
                "coingecko market_chart invalid JSON",
                context={"provider_id": self.provider_id},
            ) from exc
        if not isinstance(prices, list):
            raise ProviderProtocolError(
                "coingecko market_chart has no prices list",
                context={"provider_id": self.provider_id},
            )
        recs = [
            RawRecord(payload={"ts_ms": p[0], "price": p[1]})
            for p in prices
            if isinstance(p, (list, tuple)) and len(p) >= 2
        ]
        self.record_success()
        return self._wrap(recs,
                          source_ref=f"coingecko://chart/{coin}")

    def _wrap(self, records: Sequence[RawRecord],
              *, source_ref: str) -> ProviderResult:
        from ..types import SourceMeta

        return ProviderResult(
            records=tuple(records),
            source=SourceMeta(
                provider_id=self.provider_id,
                source_ref=source_ref,
                retrieved_at=datetime.now(timezone.utc).isoformat(),
                data_latency=DataLatency.DELAYED,
                attribution="CoinGecko (free public API terms)",
            ),
        )


__all__ = ["CoinGeckoProvider", "DEFAULT_BASE_URL"]
