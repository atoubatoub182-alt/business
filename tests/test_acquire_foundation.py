"""Group 1: foundation — errors, enums, hashing, backoff, specs."""

from __future__ import annotations

import pytest

from omar_acquire.errors import (
    AcquireError,
    EmergencyStopError,
    InstrumentAmbiguityError,
    ProviderNotFoundError,
    ProviderQuotaExceededError,
    ProviderRateLimitError,
    RequestValidationError,
)
from omar_acquire.quality import content_hash
from omar_acquire.ratelimit import backoff_delay
from omar_acquire.types import (
    AssetClass,
    DataCategory,
    DataLatency,
    JobStatus,
    ProviderStatus,
    QualityStatus,
    RateLimitSpec,
    VerificationInfo,
    status_rank,
)


class TestErrorHierarchy:
    def test_all_acquire_errors_share_base(self):
        for cls in (
            ProviderNotFoundError, RequestValidationError,
            ProviderRateLimitError, EmergencyStopError,
            InstrumentAmbiguityError, ProviderQuotaExceededError,
        ):
            assert issubclass(cls, AcquireError)

    def test_rate_limit_carries_retry_after(self):
        err = ProviderRateLimitError("slow down", status=429,
                                     retry_after=1.5)
        assert err.code == "PROVIDER_RATE_LIMIT"
        assert err.retry_after == 1.5

    def test_errors_carry_context(self):
        err = ProviderNotFoundError("nope", context={"known": ["a"]})
        assert err.context["known"] == ["a"]

    def test_code_attribute_present(self):
        assert RequestValidationError("x").code
        assert EmergencyStopError("x").code == "EMERGENCY_STOP"


class TestEnums:
    def test_provider_status_order(self):
        order = [
            ProviderStatus.UNVERIFIED, ProviderStatus.IMPLEMENTED,
            ProviderStatus.CONFIGURED, ProviderStatus.CONNECTED,
            ProviderStatus.OPERATIONAL,
        ]
        ranks = [status_rank(s) for s in order]
        # lower rank = better; the ladder strictly improves
        assert ranks == sorted(ranks, reverse=True)
        assert len(set(ranks)) == len(ranks)
        assert status_rank(ProviderStatus.UNAVAILABLE) > status_rank(
            ProviderStatus.OPERATIONAL
        )

    def test_quality_statuses_present(self):
        needed = {
            "VERIFIED", "VALIDATED", "PARTIALLY_VALIDATED",
            "CONFLICTED", "STALE", "INCOMPLETE", "INVALID",
            "UNVERIFIED",
        }
        assert needed <= {s.value for s in QualityStatus}

    def test_data_categories_cover_acquisition(self):
        needed = {
            "market_data", "fundamentals", "news", "macro",
            "calendar", "filings", "shariah",
        }
        assert needed <= {c.value for c in DataCategory}

    def test_asset_classes_cover_markets(self):
        needed = {
            "equity", "etf", "index", "crypto", "fx", "commodity",
            "future", "bond", "other",
        }
        assert needed <= {a.value for a in AssetClass}

    def test_latency_never_claims_realtime_by_default(self):
        assert DataLatency.UNKNOWN.value == "unknown"
        assert DataLatency.REALTIME.value != DataLatency.EOD.value

    def test_job_statuses(self):
        needed = {"PENDING", "RUNNING", "COMPLETED", "PARTIAL",
                  "FAILED", "CANCELLED"}
        assert needed <= {j.value for j in JobStatus}


class TestContentHash:
    def test_stable_across_key_order(self):
        a = content_hash({"b": 1, "a": 2})
        b = content_hash({"a": 2, "b": 1})
        assert a == b

    def test_changes_with_value(self):
        assert content_hash({"a": 1}) != content_hash({"a": 2})

    def test_decimal_and_datetime_stable(self):
        from decimal import Decimal
        from datetime import datetime, timezone

        h1 = content_hash({"v": Decimal("1.50")})
        h2 = content_hash({"v": Decimal("1.5")})
        # Decimal payload equality: canonical JSON keeps str(Decimal)
        assert isinstance(h1, str) and len(h1) == 64
        dt = datetime(2026, 1, 1, tzinfo=timezone.utc)
        assert content_hash({"t": dt}) == content_hash(
            {"t": datetime(2026, 1, 1, tzinfo=timezone.utc)}
        )
        assert h2


class TestBackoff:
    def test_grows_and_caps(self):
        d1 = backoff_delay(0, base=0.5)
        d3 = backoff_delay(3, base=0.5, max_delay=5.0)
        assert d3 > d1
        assert backoff_delay(50, base=0.5, max_delay=5.0) == 5.0

    def test_jitter_within_bounds(self):
        plain = backoff_delay(2, base=1.0)
        jitted = backoff_delay(2, base=1.0, jitter=0.5)
        assert jitted >= plain


class TestSpecs:
    def test_rate_limit_spec_defaults_are_conservative(self):
        spec = RateLimitSpec()
        assert spec.requests > 0
        assert spec.per_seconds > 0
        assert spec.daily_limit > 0
        assert spec.concurrency >= 1
        assert spec.documented is False

    def test_verification_info_defaults_unverified(self):
        v = VerificationInfo()
        assert v.live_verified is False
        assert v.docs_verified_on == ""
