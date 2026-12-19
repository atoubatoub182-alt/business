"""ECB Data Portal — official European Central Bank statistics.

Docs: https://data.ecb.europa.eu/  (SDMX data portal)
API:  https://data-api.ecb.europa.eu/service/data/{flow}/{key}
      ?format=jsondata&lastNObs=N[&startPeriod=&endPeriod=]
Verified live on 2026-12-19 via fetch: ``service/data/EXR/D.USD.EUR.
SP00.A?format=jsondata&lastNObs=2`` returned SDMX-JSON with real
observations — response SHAPE verified against production. No API key.
The runtime sandbox still has no egress for the engine's own HTTP
client, so end-to-end live calls remain untested from here.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ..errors import ProviderProtocolError, RequestValidationError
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

DEFAULT_BASE_URL = "https://data-api.ecb.europa.eu"

#: documented default flow: EXR = exchange rates, key format
#: {CURRENCY}.{BASE}.SP{freq}.{suffix} e.g. D.USD.EUR.SP00.A (daily USD/EUR)
DEFAULT_EXR_KEY = "D.USD.EUR.SP00.A"


class EcbProvider(DataProvider):
    metadata = ProviderMetadata(
        provider_id="ecb",
        name="ECB Data Portal",
        version="1.0",
        description="ECB official statistics (exchange rates, rates, prices)",
        capabilities=ProviderCapabilities(
            asset_classes=frozenset({AssetClass.FX, AssetClass.COMMODITY}),
            data_categories=frozenset({
                DataCategory.MARKET_DATA, DataCategory.MACRO,
            }),
            intervals=frozenset({"1d"}),
            historical=True,
            realtime=False,
            latency=DataLatency.EOD,
            update_frequency=Frequency.DAILY,
            supports_batch=False,
            supports_incremental=True,
        ),
        rate_limit=RateLimitSpec(
            requests=5, per_seconds=1.0, daily_limit=1_000,
            concurrency=2, documented=False,
            note="no numeric public limit verified; conservative default",
        ),
        licensing=(
            "ECB data — free reuse with attribution "
            "(© European Central Bank, source: ECB Data Portal)"
        ),
        limitations=(
            "close-only observations (no OHLCV at this flow)",
            "reference rates published on TARGET business days",
            "series keys are SDMX paths — custom keys must be configured",
        ),
        verification=VerificationInfo(
            docs_url="https://data.ecb.europa.eu/",
            docs_verified_on="2026-12-19",
            live_verified=True,
            live_note=(
                "SDMX-JSON response shape verified against production "
                "endpoint 2026-12-19 (EXR/D.USD.EUR.SP00.A); engine-side "
                "egress unavailable in sandbox — full client path "
                "untested from runtime"
            ),
        ),
        homepage="https://data.ecb.europa.eu/",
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

    @staticmethod
    def fx_key(quote: str, base: str = "EUR", freq: str = "D") -> str:
        """Build an EXR series key: e.g. D.USD.EUR.SP00.A."""
        q = quote.upper()
        b = base.upper()
        if q == b:
            raise RequestValidationError(
                "quote equals base currency",
                context={"currency": q},
            )
        return f"{freq}.{q}.{b}.SP00.A"

    def _fetch_series(
        self, key: str, *, start: str = "", end: str = "", last_n: int = 0
    ) -> ProviderResult:
        self.require_configured()
        params: dict[str, Any] = {"format": "jsondata"}
        if last_n:
            params["lastNObs"] = last_n
        if start:
            params["startPeriod"] = start
        if end:
            params["endPeriod"] = end
        path = f"/service/data/{key}"
        resp = self.http.get(path, params)
        url = self.http.build_url(path, params)
        classify_http_status(resp, provider_id=self.provider_id, url=url)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderProtocolError(
                "ecb returned invalid JSON",
                context={"provider_id": self.provider_id},
            ) from exc
        recs = self._parse_sdmx_json(data, key=key)
        self.record_success()
        from ..types import SourceMeta

        return ProviderResult(
            records=tuple(recs),
            source=SourceMeta(
                provider_id=self.provider_id,
                source_ref=f"ecb://{key}",
                retrieved_at=datetime.now(timezone.utc).isoformat(),
                data_latency=DataLatency.EOD,
                attribution="© European Central Bank, source: ECB Data Portal",
            ),
        )

    @staticmethod
    def _parse_sdmx_json(data: Any, *, key: str) -> list[RawRecord]:
        """Parse the SDMX-JSON structure verified against production.

        Shape: {header, dataSets:[{series:{"0:0:...": {observations:
        {"0": [value, flags], ...}}}]}], dimension: {observation: [dates]}}
        """
        if not isinstance(data, Mapping):
            raise ProviderProtocolError(
                "ecb response not an object",
                context={"provider_id": "ecb"},
            )
        datasets = data.get("dataSets")
        dimension = ((data.get("dimension") or {}).get("observation")
                     or {})
        dates = dimension if isinstance(dimension, list) else []
        # observation time index may live under dimension id mapping
        time_index = None
        for entry in (data.get("dimension") or {}).values():
            if isinstance(entry, Mapping) and "categories" in entry:
                time_index = entry["categories"]
                break
        if time_index is None:
            time_index = dates
        recs: list[RawRecord] = []
        if not isinstance(datasets, list) or not datasets:
            return recs
        series_map = (datasets[0] or {}).get("series") or {}
        for series_key, series in series_map.items():
            observations = (series or {}).get("observations") or {}
            for pos_text, obs in observations.items():
                try:
                    pos = int(pos_text)
                except ValueError:
                    continue
                if not isinstance(obs, (list, tuple)) or not obs:
                    continue
                value = obs[0]
                if value is None:
                    continue          # missing observation preserved as skip
                ts = (
                    str(time_index[pos]) if pos < len(time_index) else ""
                )
                recs.append(
                    RawRecord(
                        payload={
                            "series_id": key,
                            "series_key": str(series_key),
                            "period": ts,
                            "observation_date": ts or None,
                            "value": value,
                            "units": "",
                            "frequency": "daily",
                            "source": "ECB",
                        }
                    )
                )
        recs.sort(key=lambda r: str(r.payload.get("period") or ""))
        return recs

    def get_close_series(
        self, instrument: Any, *, start: str, end: str
    ) -> ProviderResult:
        quote = getattr(instrument, "quote_currency", "") or ""
        base = getattr(instrument, "base_currency", "") or "EUR"
        if not quote:
            raise RequestValidationError(
                "instrument lacks quote_currency for ECB FX key",
                context={"instrument_id":
                         getattr(instrument, "instrument_id", "?")},
            )
        key = self.fx_key(quote, base)
        return self._fetch_series(key, start=start, end=end)

    def get_quotes(self, instruments: Sequence[Any]) -> ProviderResult:
        """Latest observation per instrument (sequential keys; each
        call is one rate-limited request)."""
        all_recs: list[RawRecord] = []
        source = None
        for inst in instruments:
            result = self.get_close_series(
                inst, start="", end=""
            ) if False else self._latest_for(inst)
            all_recs.extend(result.records)
            source = result.source
        from ..types import SourceMeta

        return ProviderResult(
            records=tuple(all_recs),
            source=source or SourceMeta(
                provider_id=self.provider_id,
                source_ref="ecb://latest",
                retrieved_at=datetime.now(timezone.utc).isoformat(),
            ),
        )

    def _latest_for(self, instrument: Any) -> ProviderResult:
        quote = getattr(instrument, "quote_currency", "") or ""
        base = getattr(instrument, "base_currency", "") or "EUR"
        key = self.fx_key(quote, base)
        return self._fetch_series(key, last_n=1)

    def get_macro_series(
        self, indicator: str, *, geography: str, start: str, end: str
    ) -> ProviderResult:
        """Custom SDMX key via options: indicator may be a raw ECB
        series key (documented — only configured keys are fetched)."""
        key = indicator
        if not key or "." not in key:
            raise RequestValidationError(
                "ecb macro indicator must be a full SDMX series key "
                "(configure options.series_keys for known indicators)",
                context={"indicator": indicator,
                         "geography": geography},
            )
        return self._fetch_series(key, start=start, end=end)


__all__ = ["EcbProvider", "DEFAULT_BASE_URL", "DEFAULT_EXR_KEY"]
