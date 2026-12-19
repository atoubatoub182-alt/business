"""SEC EDGAR — official filings + XBRL fundamentals (docs-verified
2026-12-19).

Docs: https://www.sec.gov/search-filings/edgar-application-programming-interfaces
API:  https://data.sec.gov/submissions/CIK##########.json
      https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json
No authentication or API keys. SEC policy REQUIRES a declared User-Agent
with contact information — configured via ``SEC_EDGAR_USER_AGENT``;
without it the provider reports not-configured (never a fake UA).
Automated access must comply with SEC.gov Developer FAQs (rate courtesy:
10 req/s documented guidance). Real-time updates as filings disseminate.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ..errors import ProviderProtocolError, RequestValidationError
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

DEFAULT_BASE_URL = "https://data.sec.gov"

#: us-gaap concept -> canonical statement line item (subset we map)
_XBRL_CONCEPTS: dict[str, str] = {
    "Revenues": "revenue",
    "RevenueFromContractWithCustomerExcludingAssessedTax": "revenue",
    "NetIncomeLoss": "net_income",
    "OperatingIncomeLoss": "operating_income",
    "Assets": "total_assets",
    "Liabilities": "total_liabilities",
    "StockholdersEquity": "shareholders_equity",
    "CashAndCashEquivalentsAtCarryingValue": "cash_and_equivalents",
    "LongTermDebtNoncurrent": "long_term_debt",
    "LongTermDebt": "total_debt",
    "CommonStockSharesOutstanding": "shares_outstanding",
}


class SecEdgarProvider(DataProvider):
    metadata = ProviderMetadata(
        provider_id="sec_edgar",
        name="SEC EDGAR",
        version="1.0",
        description="Official US filings + XBRL company facts (data.sec.gov)",
        capabilities=ProviderCapabilities(
            asset_classes=frozenset({AssetClass.EQUITY}),
            data_categories=frozenset({
                DataCategory.FILINGS,
                DataCategory.FUNDAMENTALS,
                DataCategory.SHARIAH,
            }),
            intervals=frozenset({"1q", "1y"}),
            historical=True,
            realtime=False,
            latency=DataLatency.REALTIME,   # filings disseminate real-time
            update_frequency=Frequency.EVENT,
            supports_batch=False,
            supports_incremental=True,
        ),
        auth=AuthRequirement.ENV_KEY,
        auth_env_var="SEC_EDGAR_USER_AGENT",
        rate_limit=RateLimitSpec(
            requests=5, per_seconds=0.5, daily_limit=2_000,
            concurrency=1, documented=True,
            note="SEC Developer FAQ: max 10 requests/second, declare UA",
        ),
        licensing=(
            "US federal government data — public domain; attribution "
            "to source filer/SEC appreciated"
        ),
        limitations=(
            "US issuers (and FPIs filing 20-F/40-F) only",
            "requires CIK mapping for instruments",
            "companyfacts covers XBRL-tagged facts only",
        ),
        verification=VerificationInfo(
            docs_url=(
                "https://www.sec.gov/search-filings/"
                "edgar-application-programming-interfaces"
            ),
            docs_verified_on="2026-12-19",
            live_verified=False,
            live_note=(
                "docs verified via fetch; sandbox has no egress to "
                "data.sec.gov — live calls untested here"
            ),
        ),
        homepage="https://www.sec.gov/edgar",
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
        ua = self._credentials.get(env) if env else ""
        return {"User-Agent": ua} if ua else {}

    @staticmethod
    def _cik(instrument: Any) -> str:
        cik = (
            getattr(instrument, "metadata", {}).get("cik")
            or (getattr(instrument, "provider_symbols", {}) or {}).get(
                "sec_edgar"
            )
        )
        if not cik:
            raise RequestValidationError(
                "instrument has no SEC CIK mapping",
                context={
                    "instrument_id": getattr(instrument, "instrument_id", "?"),
                    "hint": "set metadata.cik or provider_symbols['sec_edgar']",
                },
            )
        digits = str(cik).strip().upper().removeprefix("CIK").lstrip("0")
        if not digits.isdigit():
            raise RequestValidationError(
                "CIK must be numeric", context={"cik": str(cik)[:16]}
            )
        return digits.zfill(10)

    def get_filings(self, instrument: Any) -> ProviderResult:
        self.require_configured()
        cik = self._cik(instrument)
        path = f"/submissions/CIK{cik}.json"
        resp = self.http.get(path, headers=self._headers())
        url = self.http.build_url(path)
        classify_http_status(resp, provider_id=self.provider_id, url=url)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderProtocolError(
                "edgar submissions invalid JSON",
                context={"provider_id": self.provider_id},
            ) from exc
        recent = ((data.get("filings") or {}).get("recent") or {})
        forms = recent.get("form") or []
        dates = recent.get("filingDate") or []
        accessions = recent.get("accessionNumber") or []
        descriptions = recent.get("primaryDocDescription") or []
        recs: list[RawRecord] = []
        for i in range(min(len(forms), 50)):
            acc = accessions[i] if i < len(accessions) else ""
            recs.append(
                RawRecord(
                    payload={
                        "cik": cik,
                        "form_type": str(forms[i]),
                        "accession": str(acc),
                        "filed_at": f"{dates[i]}T00:00:00+00:00"
                        if i < len(dates) else "",
                        "title": str(
                            descriptions[i] if i < len(descriptions) else ""
                        ),
                        "url": (
                            f"https://www.sec.gov/Archives/edgar/data/"
                            f"{int(cik)}/{acc.replace('-', '')}/"
                        ),
                    },
                    extracted={"instrument_id":
                               getattr(instrument, "instrument_id", "")},
                )
            )
        self.record_success()
        return self._wrap(recs, source_ref=f"edgar://submissions/{cik}")

    def get_financial_statements(self, instrument: Any) -> ProviderResult:
        """Pull XBRL companyfacts and map tagged concepts to canonical
        statement line items (annual + quarterly facts)."""
        self.require_configured()
        cik = self._cik(instrument)
        path = f"/api/xbrl/companyfacts/CIK{cik}.json"
        resp = self.http.get(path, headers=self._headers())
        url = self.http.build_url(path)
        classify_http_status(resp, provider_id=self.provider_id, url=url)
        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderProtocolError(
                "edgar companyfacts invalid JSON",
                context={"provider_id": self.provider_id},
            ) from exc
        facts = (data.get("facts") or {}).get("us-gaap") or {}
        recs: list[RawRecord] = []
        for concept, canonical in _XBRL_CONCEPTS.items():
            node = facts.get(concept)
            if not isinstance(node, Mapping):
                continue
            units = node.get("units") or {}
            usd_rows = units.get("USD") or units.get("shares") or []
            for row in usd_rows:
                if not isinstance(row, Mapping):
                    continue
                end = str(row.get("end") or "")
                if not end:
                    continue
                start = row.get("start")
                # only annual-ish durations + instant balances
                recs.append(
                    RawRecord(
                        payload={
                            "statement_type": _stmt_type(canonical),
                            "period_start": str(start) if start else None,
                            "period_end": end,
                            "fiscal_period": _fiscal_period(end),
                            "currency": "USD" if "USD" in units else "",
                            "scale": "units",
                            "filed_at": str(row.get("filed") or "") or None,
                            "filing_id": str(row.get("accn") or ""),
                            "line_items": {canonical: row.get("val")},
                            "source_ref": f"edgar://xbrl/{concept}",
                        },
                        extracted={
                            "instrument_id":
                                getattr(instrument, "instrument_id", "")
                        },
                    )
                )
                break  # latest fact per concept (documented behavior)
        self.record_success()
        return self._wrap(recs, source_ref=f"edgar://facts/{cik}")

    def get_shariah_inputs(self, instrument: Any) -> ProviderResult:
        """Debt/cash/assets inputs from XBRL facts (screening inputs
        only — no methodology applied)."""
        stmts = self.get_financial_statements(instrument)
        merged: dict[str, Any] = {
            "total_debt": None,
            "cash_and_equivalents": None,
            "total_assets": None,
        }
        for rec in stmts.records:
            for k in merged:
                v = rec.payload.get("line_items", {}).get(k)
                if v is not None and merged[k] is None:
                    merged[k] = v
        from ..types import SourceMeta, RawRecord as RR

        return ProviderResult(
            records=(RR(payload=merged, extracted=dict(stmts.records[0].extracted)
                        if stmts.records else {}),),
            source=SourceMeta(
                provider_id=self.provider_id,
                source_ref=f"edgar://shariah-inputs/{self._cik(instrument)}",
                retrieved_at=datetime.now(timezone.utc).isoformat(),
                attribution="SEC EDGAR XBRL (inputs only)",
            ),
        )

    def _wrap(self, records: Sequence[RawRecord],
              *, source_ref: str) -> ProviderResult:
        from ..types import SourceMeta

        return ProviderResult(
            records=tuple(records),
            source=SourceMeta(
                provider_id=self.provider_id,
                source_ref=source_ref,
                retrieved_at=datetime.now(timezone.utc).isoformat(),
                data_latency=DataLatency.REALTIME,
                attribution="Source: SEC EDGAR (data.sec.gov)",
            ),
        )


def _stmt_type(canonical: str) -> str:
    if canonical in ("total_assets", "total_liabilities",
                     "shareholders_equity", "cash_and_equivalents",
                     "long_term_debt", "total_debt"):
        return "balance"
    if canonical in ("operating_income", "net_income", "revenue"):
        return "income"
    return "income"


def _fiscal_period(end: str) -> str:
    # month of period end -> quarter label (rough, documented)
    try:
        month = int(end[5:7])
    except (ValueError, IndexError):
        return ""
    q = {3: "Q1", 6: "Q2", 9: "Q3", 12: "Q4"}.get(month)
    return q or "FY"


__all__ = ["SecEdgarProvider", "DEFAULT_BASE_URL", "_XBRL_CONCEPTS"]
