"""World Bank — macroeconomic indicators (docs-verified 2026-12-19).

Docs: https://datahelpdesk.worldbank.org/knowledgebase/topics/125589
API:  https://api.worldbank.org/v2/country/{geo}/indicator/{code}
      ?format=json&date=start:end&per_page=...
Response: [pagination, [ {indicator, country, date, value, unit, ...} ]]
No API key. Value may be null for missing observations — preserved as
None (never zero). CC-BY 4.0 data with attribution.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ..errors import ProviderProtocolError, RequestValidationError
from ..types import (
    AssetClass,
    DataCategory,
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

DEFAULT_BASE_URL = "https://api.worldbank.org"

#: well-known indicator codes (World Bank Open Data catalog)
INDICATORS: dict[str, str] = {
    "inflation": "FP.CPI.TOTL.ZG",
    "gdp": "NY.GDP.MKTP.CD",
    "gdp_growth": "NY.GDP.MKTP.KD.ZG",
    "unemployment": "SL.UEM.TOTL.ZS",
    "interest_rate": "FR.INR.RINR",
    "central_bank_rate": "FR.INR.DPOL",
    "govt_debt": "GC.DOD.TOTL.GD.ZS",
    "population": "SP.POP.TOTL",
}


class WorldBankProvider(DataProvider):
    metadata = ProviderMetadata(
        provider_id="worldbank",
        name="World Bank Open Data",
        version="v2",
        description="Country macro indicators (inflation, GDP, debt…)",
        capabilities=ProviderCapabilities(
            asset_classes=frozenset(),
            data_categories=frozenset({
                DataCategory.MACRO, DataCategory.CALENDAR,
            }),
            intervals=frozenset({"1mo", "1q", "1y"}),
            historical=True,
            realtime=False,
            update_frequency=Frequency.MONTHLY,
            supports_batch=True,
            supports_incremental=True,
        ),
        rate_limit=RateLimitSpec(
            requests=5, per_seconds=1.0, daily_limit=1_000,
            concurrency=2, documented=False,
            note="provider publishes rate guidance, not a numeric cap",
        ),
        licensing=(
            "World Bank Open Data — CC BY 4.0; attribution required "
            "(source: World Bank)"
        ),
        limitations=(
            "annual/quarterly frequency only for most indicators",
            "values can be null (missing) — preserved as None",
            "publication lags months behind the observation period",
        ),
        verification=VerificationInfo(
            docs_url=(
                "https://datahelpdesk.worldbank.org/knowledgebase/"
                "articles/898590-public-api-queries"
            ),
            docs_verified_on="2026-12-19",
            live_verified=False,
            live_note=(
                "docs verified via fetch; sandbox has no egress to "
                "api.worldbank.org — live calls untested here"
            ),
        ),
        homepage="https://data.worldbank.org/",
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
    def indicator_code(indicator: str) -> str:
        """Accept a known alias or a raw World Bank code."""
        if indicator in INDICATORS:
            return INDICATORS[indicator]
        # raw codes look like FP.CPI.TOTL.ZG
        if "." in indicator and indicator.replace(".", "").isalnum():
            return indicator
        raise RequestValidationError(
            "unknown macro indicator alias",
            context={
                "indicator": indicator,
                "known": sorted(INDICATORS),
            },
        )

    def get_macro_series(
        self, indicator: str, *, geography: str, start: str, end: str
    ) -> ProviderResult:
        self.require_configured()
        code = self.indicator_code(indicator)
        geo = geography.strip() or "WLD"
        params = {
            "format": "json",
            "date": f"{start[:4]}:{end[:4]}",
            "per_page": 1000,
        }
        path = f"/v2/country/{geo}/indicator/{code}"
        resp = self.http.get(path, params)
        url = self.http.build_url(path, params)
        classify_http_status(resp, provider_id=self.provider_id, url=url)
        try:
            parsed = resp.json()
        except ValueError as exc:
            raise ProviderProtocolError(
                "worldbank returned invalid JSON",
                context={"provider_id": self.provider_id},
            ) from exc
        if not isinstance(parsed, list) or len(parsed) < 2:
            raise ProviderProtocolError(
                "worldbank response shape unexpected",
                context={"provider_id": self.provider_id},
            )
        rows = parsed[1]
        if not isinstance(rows, list):
            raise ProviderProtocolError(
                "worldbank indicator rows missing",
                context={"provider_id": self.provider_id},
            )
        recs: list[RawRecord] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            # value None = missing observation (kept, never zero)
            recs.append(
                RawRecord(
                    payload={
                        "series_id": f"{geo}.{code}",
                        "period": str(row.get("date") or ""),
                        "value": row.get("value"),
                        "observation_date": f"{row.get('date')}-12-31"
                        if str(row.get("date") or "").isdigit()
                        else None,
                        "units": str(
                            (row.get("unit") or "")
                            or _unit_for(indicator)
                        ),
                        "frequency": "annual",
                        "geography": str(
                            (row.get("country") or {}).get("value", geo)
                            if isinstance(row.get("country"), Mapping)
                            else geo
                        ),
                        "source": "World Bank",
                        "indicator_name": str(
                            (row.get("indicator") or {}).get("value", "")
                            if isinstance(row.get("indicator"), Mapping)
                            else ""
                        ),
                    }
                )
            )
        self.record_success()
        return self._wrap(recs,
                          source_ref=f"worldbank://{geo}/{code}")

    def get_economic_calendar(
        self, *, start: str, end: str, geography: str = ""
    ) -> ProviderResult:
        """World Bank publishes no forward calendar — explicit no-op
        capability (returns empty, never fabricated events)."""
        self.require_configured()
        self.record_success()
        return self._wrap([], source_ref="worldbank://calendar/empty")

    def _wrap(self, records: Sequence[RawRecord],
              *, source_ref: str) -> ProviderResult:
        from ..types import SourceMeta

        return ProviderResult(
            records=tuple(records),
            source=SourceMeta(
                provider_id=self.provider_id,
                source_ref=source_ref,
                retrieved_at=datetime.now(timezone.utc).isoformat(),
                attribution="Source: World Bank (CC BY 4.0)",
            ),
        )


def _unit_for(indicator: str) -> str:
    return {
        "inflation": "percent",
        "gdp": "USD",
        "gdp_growth": "percent",
        "unemployment": "percent",
        "interest_rate": "percent",
        "central_bank_rate": "percent",
        "govt_debt": "percent of GDP",
        "population": "persons",
    }.get(indicator, "")


__all__ = ["WorldBankProvider", "INDICATORS", "DEFAULT_BASE_URL"]
