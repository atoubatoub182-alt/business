"""Group 16: SEC EDGAR connector — submissions fixtures, XBRL company
facts mapping, declared User-Agent requirement (no key, but a contact
string the SEC policy requires)."""

from __future__ import annotations

import json

import pytest

from omar_acquire.errors import (
    ProviderNotConfiguredError,
    ProviderProtocolError,
)
from omar_acquire.http import HttpResponse, MockTransport, SafeHttpClient
from omar_acquire.instruments import Instrument
from omar_acquire.providers import SecEdgarProvider
from omar_acquire.security import CredentialLoader
from omar_acquire.types import AuthRequirement, DataCategory

AAPL_SEC = Instrument.create(
    "AAPL", "equity", exchange="NASDAQ", quote_currency="USD",
    provider_symbols={"sec_edgar": "0000320193"},
)

SUBMISSIONS = {
    "cik": "0000320193",
    "name": "Apple Inc.",
    "filings": {
        "recent": {
            "form": ["10-Q", "8-K"],
            "filingDate": ["2026-10-25", "2026-11-02"],
            "accessionNumber": ["0000320193-26-000123",
                                "0000320193-26-000130"],
            "primaryDocDescription": ["Quarterly report",
                                      "Current report"],
        }
    },
}

COMPANYFACTS = {
    "cik": 320193,
    "facts": {
        "us-gaap": {
            "RevenueFromContractWithCustomerExcludingAssessedTax": {
                "units": {
                    "USD": [
                        {"end": "2026-09-27", "val": 94930000000,
                         "accn": "0000320193-26-000123",
                         "filed": "2026-10-25",
                         "start": "2026-06-29", "fy": 2026,
                         "fp": "Q3", "form": "10-Q"},
                    ]
                }
            }
        }
    },
}


def _provider(routes: dict[str, object], ua: str | None) -> SecEdgarProvider:
    creds = CredentialLoader(
        {"SEC_EDGAR_USER_AGENT": ua} if ua else {}
    )
    t = MockTransport()
    for prefix, payload in routes.items():
        body = payload if isinstance(payload, bytes) else json.dumps(
            payload
        ).encode()
        t.add(prefix, HttpResponse(
            status=200,
            headers={"content-type": "application/json"},
            body=body, url=prefix,
        ))
    return SecEdgarProvider(
        http=SafeHttpClient(transport=t, host_suffix=".sec.gov"),
        credentials=creds,
    )


class TestMetadataHonesty:
    def test_auth_is_env_user_agent(self):
        meta = SecEdgarProvider.metadata
        assert meta.auth is AuthRequirement.ENV_KEY
        assert meta.auth_env_var == "SEC_EDGAR_USER_AGENT"

    def test_serves_filings_and_fundamentals(self):
        caps = SecEdgarProvider.metadata.capabilities
        assert caps.serves(category=DataCategory.FILINGS)
        assert caps.serves(category=DataCategory.FUNDAMENTALS)

    def test_no_key_but_contact_required(self):
        p = _provider({}, ua=None)
        assert p.is_configured is False
        with pytest.raises(ProviderNotConfiguredError):
            p.require_configured()


class TestFilings:
    def test_parses_submissions(self):
        p = _provider({
            "https://data.sec.gov/submissions/": SUBMISSIONS,
        }, ua="Test Test User test@example.com")
        res = p.get_filings(AAPL_SEC)
        assert len(res.records) == 2
        first = res.records[0].payload
        assert first["form_type"] == "10-Q"
        assert first["cik"] == "0000320193"
        assert first["filed_at"].startswith("2026-10-25")
        assert "sec.gov" in first["url"]

    def test_user_agent_header_sent(self):
        p = _provider({
            "https://data.sec.gov/submissions/": SUBMISSIONS,
        }, ua="Test Test User test@example.com")
        p.get_filings(AAPL_SEC)
        last = p.http.transport.calls[-1]
        assert last["headers"]["User-Agent"] == (
            "Test Test User test@example.com"
        )

    def test_missing_cik_mapping_raises(self):
        p = _provider({
            "https://data.sec.gov/submissions/": SUBMISSIONS,
        }, ua="x y@z.com")
        naked = Instrument.create("NOCIK", "equity", exchange="X")
        from omar_acquire.errors import RequestValidationError

        with pytest.raises(RequestValidationError):
            p.get_filings(naked)


class TestCompanyFacts:
    def test_statement_line_items_mapped(self):
        p = _provider({
            "https://data.sec.gov/api/xbrl/companyfacts/": COMPANYFACTS,
        }, ua="Test User test@example.com")
        res = p.get_financial_statements(AAPL_SEC)
        assert res.records
        payload = res.records[0].payload
        assert payload["statement_type"]
        assert payload["period_end"]
        assert payload["line_items"], "XBRL concepts must map to items"
        assert payload["currency"] == "USD"

    def test_bad_json_rejected(self):
        p = _provider({
            "https://data.sec.gov/submissions/": b"not-json",
        }, ua="x y@z.com")
        with pytest.raises(ProviderProtocolError):
            p.get_filings(AAPL_SEC)
