"""Group 7: security — SSRF/URL validation, credential handling,
redaction, provider content treated as untrusted."""

from __future__ import annotations

import pytest

from omar_acquire.errors import (
    RequestValidationError,
    UnsafeURLError,
)
from omar_acquire.http import _redact_url, validate_url
from omar_acquire.security import (
    CredentialLoader,
    assert_no_secrets_in_text,
    redact_headers,
)


class TestUrlValidation:
    def test_https_allowed(self):
        assert validate_url("https://api.example.com/v1") == (
            "https://api.example.com/v1"
        )

    def test_http_scheme_rejected_by_default(self):
        with pytest.raises(UnsafeURLError):
            validate_url("http://api.example.com/v1")

    def test_http_allowed_when_explicit(self):
        url = "http://api.example.com/v1"
        assert validate_url(url, allowed_schemes=("https", "http")) == url

    def test_file_scheme_rejected(self):
        with pytest.raises(UnsafeURLError):
            validate_url("file:///etc/passwd")

    def test_loopback_rejected(self):
        with pytest.raises(UnsafeURLError):
            validate_url("https://127.0.0.1/admin")
        with pytest.raises(UnsafeURLError):
            validate_url("https://localhost/x")

    def test_private_range_rejected(self):
        with pytest.raises(UnsafeURLError):
            validate_url("https://10.0.0.5/internal")
        with pytest.raises(UnsafeURLError):
            validate_url("https://192.168.1.1/router")

    def test_link_local_rejected(self):
        with pytest.raises(UnsafeURLError):
            validate_url("https://169.254.169.254/meta")

    def test_credentials_in_url_rejected(self):
        with pytest.raises(UnsafeURLError):
            validate_url("https://user:pass@api.example.com/x")

    def test_host_suffix_pinning(self):
        validate_url(
            "https://data.sec.gov/x", require_host_suffix=".sec.gov"
        )
        with pytest.raises(UnsafeURLError):
            validate_url(
                "https://evil.example.com/x",
                require_host_suffix=".sec.gov",
            )

    def test_allow_private_for_tests(self):
        url = "http://127.0.0.1:8080/x"
        assert validate_url(
            url, allowed_schemes=("http",), allow_private=True
        ) == url


class TestRedaction:
    def test_query_secrets_redacted(self):
        out = _redact_url("https://a.b/c?api_key=SECRET123&q=1")
        # every query value is masked — tokens hide in any param
        assert "SECRET123" not in out
        assert "q=1" not in out
        assert "api_key=REDACTED" in out

    def test_sensitive_headers_masked(self):
        out = redact_headers({
            "Authorization": "Bearer SECRET",
            "X-Cg-Demo-Api-Key": "cg-secret",
            "Accept": "application/json",
        })
        assert "SECRET" not in str(out)
        assert "cg-secret" not in str(out)
        assert out["Accept"] == "application/json"

    def test_secret_leak_blocked_before_persist(self):
        from omar_acquire.errors import AcquireError

        with pytest.raises(AcquireError) as ei:
            assert_no_secrets_in_text(
                "payload with TOKEN-123 inside", ["TOKEN-123"]
            )
        assert ei.value.code == "SECRET_LEAK_BLOCKED"

    def test_clean_text_passes(self):
        assert_no_secrets_in_text("normal text", ["TOKEN-123"])


class TestCredentialLoader:
    def test_env_injection_for_tests(self):
        cl = CredentialLoader({"MY_KEY": "v"})
        assert cl.get("MY_KEY") == "v"

    def test_missing_returns_empty_not_crash(self):
        cl = CredentialLoader({})
        assert cl.get("NOPE_KEY") == ""

    def test_required_missing_raises(self):
        from omar_acquire.errors import ProviderNotConfiguredError

        cl = CredentialLoader({})
        with pytest.raises(ProviderNotConfiguredError):
            cl.get("MISSING_KEY", required=True)

    def test_invalid_var_name_rejected(self):
        cl = CredentialLoader({})
        with pytest.raises(RequestValidationError):
            cl.get("../../etc/passwd")

    def test_credential_never_in_logs(self):
        cl = CredentialLoader({"SEC_EDGAR_USER_AGENT": "Me me@example.com"})
        # value available to provider code but loader repr must not leak
        assert "Me me@example.com" not in repr(cl)
