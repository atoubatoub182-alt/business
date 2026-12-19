"""Group 8: HTTP layer — SafeHttpClient, MockTransport routing,
size limits, HTTP status classification."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from omar_acquire.errors import (
    ProviderHttpError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ResponseTooLargeError,
    UnsafeURLError,
)
from omar_acquire.http import (
    HttpResponse,
    MockTransport,
    SafeHttpClient,
    UrllibTransport,
    validate_url,
)
from omar_acquire.providers.base import classify_http_status


def _resp(status: int = 200, body: bytes = b"{}", headers=None,
          url: str = "https://api.example.com/x") -> HttpResponse:
    return HttpResponse(
        status=status, headers=headers or {}, body=body, url=url
    )


def _json(payload: bytes | str, url: str = "https://x") -> HttpResponse:
    body = payload if isinstance(payload, bytes) else payload.encode()
    return HttpResponse(
        status=200, headers={"content-type": "application/json"},
        body=body, url=url,
    )


class TestMockTransport:
    def test_routes_by_longest_prefix(self):
        t = MockTransport()
        t.add("https://api.example.com", _json('{"who": "short"}'))
        t.add("https://api.example.com/v2/rates",
              _json('{"who": "long"}'))
        r = t.request("https://api.example.com/v2/rates", method="GET")
        assert r.json()["who"] == "long"

    def test_no_route_returns_404(self):
        t = MockTransport()
        r = t.request("https://unknown.example.com/x", method="GET")
        assert r.status == 404

    def test_records_calls(self):
        t = MockTransport()
        t.add("https://a.b", _json('{"ok": 1}'))
        t.request("https://a.b/c", method="GET")
        assert t.calls, "transport must record calls for assertions"
        assert t.calls[-1]["url"] == "https://a.b/c"


class TestSafeHttpClient:
    def test_build_url_joins_base_and_params(self):
        c = SafeHttpClient(
            transport=MockTransport(), base_url="https://api.example.com"
        )
        url = c.build_url("/v1/rates", {"base": "EUR", "quotes": "USD"})
        assert url == (
            "https://api.example.com/v1/rates?base=EUR&quotes=USD"
        )

    def test_none_params_dropped(self):
        c = SafeHttpClient(
            transport=MockTransport(), base_url="https://api.example.com"
        )
        url = c.build_url("/x", {"a": None, "b": "1"})
        assert url.endswith("?b=1")

    def test_rejects_private_url(self):
        t = MockTransport()
        t.add("https://", _json('{"ok": 1}'))
        c = SafeHttpClient(transport=t, base_url="https://api.example.com")
        # path traversal to internal host is impossible: base_url pinned,
        # but absolute-path override to private IP still validated
        with pytest.raises((UnsafeURLError, ProviderHttpError)):
            c.get("https://169.254.169.254/latest/meta-data")

    def test_host_suffix_enforced(self):
        t = MockTransport()
        t.add("https://data.sec.gov", _json('{"ok": 1}'))
        c = SafeHttpClient(
            transport=t, base_url="https://data.sec.gov",
            host_suffix=".sec.gov",
        )
        r = c.get("/submissions/CIK0000320193.json")
        assert r.status == 200

    def test_host_suffix_blocks_other_hosts(self):
        t = MockTransport()
        c = SafeHttpClient(
            transport=t, base_url="https://evil.example.com",
            host_suffix=".sec.gov",
        )
        with pytest.raises(UnsafeURLError):
            c.get("/x")

    def test_size_limit_enforced(self):
        t = MockTransport()
        t.add("https://big.example.com",
              HttpResponse(status=200, headers={},
                           body=b"x" * 1000,
                           url="https://big.example.com/x"))
        c = SafeHttpClient(
            transport=t, base_url="https://big.example.com",
            max_bytes=100,
        )
        with pytest.raises(ResponseTooLargeError):
            c.get("/x")

    def test_default_headers_applied(self):
        t = MockTransport()
        t.add("https://h.example.com",
              HttpResponse(status=200, headers={"content-type":
                                                "application/json"},
                           body=b"{}", url="https://h.example.com/x"))
        c = SafeHttpClient(
            transport=t, base_url="https://h.example.com",
            default_headers={"User-Agent": "test-agent/1.0"},
        )
        c.get("/x")
        last = t.calls[-1]
        assert last.get("headers", {}).get("User-Agent") == "test-agent/1.0"


class TestStatusClassification:
    def test_2xx_ok(self):
        classify_http_status(_resp(200), provider_id="p", url="u")

    def test_429_rate_limit_with_retry_after(self):
        with pytest.raises(ProviderRateLimitError) as ei:
            classify_http_status(
                _resp(429, headers={"retry-after": "7"}),
                provider_id="p", url="u",
            )
        assert ei.value.retry_after == 7.0
        assert ei.value.status == 429

    def test_429_without_retry_after(self):
        with pytest.raises(ProviderRateLimitError):
            classify_http_status(_resp(429), provider_id="p", url="u")

    def test_401_auth(self):
        from omar_acquire.errors import ProviderAuthenticationError

        with pytest.raises(ProviderAuthenticationError):
            classify_http_status(_resp(401), provider_id="p", url="u")

    def test_404_client(self):
        with pytest.raises(ProviderHttpError) as ei:
            classify_http_status(_resp(404), provider_id="p", url="u")
        assert ei.value.status == 404

    def test_5xx_server(self):
        with pytest.raises(ProviderHttpError) as ei:
            classify_http_status(_resp(503), provider_id="p", url="u")
        assert ei.value.status == 503

    def test_4xx_codes_distinct(self):
        with pytest.raises(ProviderHttpError) as e400:
            classify_http_status(_resp(400), provider_id="p", url="u")
        with pytest.raises(ProviderHttpError) as e403:
            classify_http_status(_resp(403), provider_id="p", url="u")
        assert e400.value.status == 400
        assert e403.value.status == 403


class TestUrllibTransport:
    def test_instantiation_defaults_safe(self):
        tr = UrllibTransport()
        assert tr._allow_private is False
