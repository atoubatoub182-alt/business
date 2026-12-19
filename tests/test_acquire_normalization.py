"""Group 3: central normalization engine — types, decimals, currency,
timezones, units, field maps, nulls, outliers, schema checks.

Invalid data is reported, never silently "fixed"; missing values stay
missing (never zero).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from omar_acquire.errors import NormalizationError
from omar_acquire.normalization import (
    FieldSpec,
    Normalizer,
    NormalizationReport,
    apply_scale,
    detect_outlier,
    extract_path,
    to_currency,
    to_decimal,
    to_timestamp,
)
from omar_acquire.types import DataLatency


class TestDecimal:
    def test_parses_plain(self):
        assert to_decimal("12.34") == Decimal("12.34")

    def test_parses_thousands_separator(self):
        assert to_decimal("1,234.56") == Decimal("1234.56")

    def test_none_stays_none(self):
        assert to_decimal(None) is None

    def test_missing_not_zero(self):
        assert to_decimal(None, required=False) is None
        assert to_decimal("", required=False) is None

    def test_invalid_raises(self):
        with pytest.raises(NormalizationError):
            to_decimal("not-a-number")

    def test_required_missing_raises(self):
        with pytest.raises(NormalizationError):
            to_decimal(None, required=True)


class TestCurrency:
    def test_valid_code(self):
        assert to_currency("usd") == "USD"

    def test_none_optional(self):
        assert to_currency(None, required=False) == ""

    def test_unknown_code_raises_never_invented(self):
        with pytest.raises(NormalizationError):
            to_currency("XYZ")


class TestTimestamp:
    def test_iso_utc(self):
        dt = to_timestamp("2026-12-19T10:00:00+00:00")
        assert dt == datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)

    def test_naive_assumed_utc(self):
        dt = to_timestamp("2026-12-19T10:00:00")
        assert dt.tzinfo is not None
        assert dt.utcoffset().total_seconds() == 0

    def test_date_only(self):
        dt = to_timestamp("2026-12-19")
        assert dt.year == 2026 and dt.day == 19

    def test_epoch_seconds_and_ms(self):
        s = to_timestamp(1_700_000_000)
        ms = to_timestamp(1_700_000_000_000)
        assert s == ms

    def test_zulu_suffix(self):
        assert to_timestamp("2026-12-19T10:00:00Z").day == 19

    def test_invalid_raises(self):
        with pytest.raises(NormalizationError):
            to_timestamp("yesterday-ish")

    def test_required_none_raises(self):
        with pytest.raises(NormalizationError):
            to_timestamp(None, field_name="ts", required=True)


class TestUnitsAndScale:
    def test_known_scales(self):
        v = Decimal("2")
        assert apply_scale(v, "millions") == Decimal("2000000")
        assert apply_scale(v, "units") == v

    def test_unknown_scale_raises_never_guessed(self):
        with pytest.raises(NormalizationError):
            apply_scale(Decimal("1"), "mega")

    def test_none_scale_passthrough(self):
        assert apply_scale(None, "units") is None


class TestFieldMaps:
    def test_extract_path_nested(self):
        payload = {"line_items": {"revenue": 10}}
        assert extract_path(payload, "line_items.revenue") == 10

    def test_extract_missing_returns_none(self):
        assert extract_path({"a": 1}, "b.c") is None

    def test_field_spec_mapping(self):
        n = Normalizer()
        payload = {"last_price": "10.5", "t": "2026-01-01T00:00:00Z"}
        specs = (
            FieldSpec("price", "last_price", "decimal", required=True),
            FieldSpec("ts", "t", "timestamp", required=True),
        )
        rep = NormalizationReport()
        fields = n.map_fields(payload, specs, rep)
        assert fields["price"] == Decimal("10.5")
        assert rep.ok


class TestQuoteNormalization:
    def test_valid_quote(self):
        n = Normalizer()
        rec, rep = n.normalize_quote(
            {"price": "101.5", "ts": "2026-12-19T16:00:00Z",
             "currency": "USD"},
            instrument_id="equity:NASDAQ:AAPL",
            provider_id="mock",
        )
        assert rep.ok
        assert rec["price"] == Decimal("101.5")
        assert rec["currency"] == "USD"
        assert rec["ts"].tzinfo is not None
        assert rec["provider_id"] == "mock"

    def test_missing_price_fails_not_zeroed(self):
        n = Normalizer(strict=False)
        rec, rep = n.normalize_quote(
            {"ts": "2026-12-19T16:00:00Z"},
            instrument_id="x", provider_id="mock",
        )
        assert not rep.ok
        assert rec.get("price") in (None,) or rec.get("_invalid")

    def test_latency_metadata_preserved(self):
        n = Normalizer()
        rec, rep = n.normalize_quote(
            {"price": "1", "ts": "2026-12-19T16:00:00Z",
             "latency": "delayed"},
            instrument_id="x", provider_id="mock",
        )
        assert rec["latency"] is DataLatency.DELAYED
        # delayed data must never be labeled realtime
        assert rec["latency"] is not DataLatency.REALTIME

    def test_strict_mode_raises_on_invalid(self):
        n = Normalizer(strict=True)
        with pytest.raises(NormalizationError):
            n.normalize_quote(
                {"ts": "2026-12-19T16:00:00Z"},
                instrument_id="x", provider_id="mock",
            )

    def test_raw_payload_kept_when_permitted(self):
        n = Normalizer()
        rec, _ = n.normalize_quote(
            {"price": "1", "ts": "2026-12-19T16:00:00Z",
             "internal_note": "keep"},
            instrument_id="x", provider_id="mock",
        )
        assert rec["raw"]["internal_note"] == "keep"


class TestOhlcvNormalization:
    def _bar(self, **over):
        base = {
            "ts": "2026-12-18", "open": "10", "high": "12",
            "low": "9.5", "close": "11", "volume": "1000",
            "currency": "USD",
        }
        base.update(over)
        return base

    def test_valid_bar(self):
        n = Normalizer()
        rec, rep = n.normalize_ohlcv(
            self._bar(), instrument_id="x", provider_id="m",
            interval="1d",
        )
        assert rep.ok
        assert rec["close"] == Decimal("11")
        assert rec["adjusted"] is None  # unadjusted metadata explicit

    def test_ohlc_invariant_violation_invalid_not_fixed(self):
        n = Normalizer()
        rec, rep = n.normalize_ohlcv(
            self._bar(low="15"),  # low > high is impossible
            instrument_id="x", provider_id="m", interval="1d",
        )
        assert not rep.ok
        # the impossible values were NOT rewritten
        assert rec.get("_invalid") or rec["low"] == Decimal("15")

    def test_missing_close_fails(self):
        n = Normalizer()
        _, rep = n.normalize_ohlcv(
            {"ts": "2026-12-18", "open": "1", "high": "1", "low": "1"},
            instrument_id="x", provider_id="m", interval="1d",
        )
        assert not rep.ok


class TestStatementNormalization:
    def test_line_items_and_missing_none(self):
        n = Normalizer()
        rec, rep = n.normalize_statement(
            {
                "statement_type": "income",
                "period_end": "2026-09-30",
                "currency": "USD",
                "line_items": {"revenue": "1000", "net_income": None},
            },
            instrument_id="x", provider_id="sec_edgar",
            line_item_paths={
                "revenue": "line_items.revenue",
                "net_income": "line_items.net_income",
            },
        )
        assert rep.ok
        assert rec["line_items"]["revenue"] == Decimal("1000")
        # missing financial value stays None — never 0
        assert rec["line_items"]["net_income"] is None

    def test_scale_applied_explicitly(self):
        n = Normalizer()
        rec, _ = n.normalize_statement(
            {"period_end": "2026-09-30",
             "line_items": {"revenue": "1000"}},
            instrument_id="x", provider_id="m",
            line_item_paths={"revenue": "line_items.revenue"},
            scale="millions",
        )
        assert rec["line_items"]["revenue"] == Decimal("1000000000")

    def test_original_values_preserved(self):
        n = Normalizer()
        rec, _ = n.normalize_statement(
            {"period_end": "2026-09-30",
             "line_items": {"revenue": "1,234"}},
            instrument_id="x", provider_id="m",
            line_item_paths={"revenue": "line_items.revenue"},
        )
        assert rec["original_values"]["revenue"] == "1,234"

    def test_period_and_filing_metadata_preserved(self):
        n = Normalizer()
        rec, _ = n.normalize_statement(
            {"statement_type": "balance", "period_end": "2026-09-30",
             "fiscal_period": "FY2026", "filing_id": "acc-1",
             "filed_at": "2026-10-20T00:00:00+00:00",
             "line_items": {}},
            instrument_id="x", provider_id="m",
            line_item_paths={},
        )
        assert rec["filing_id"] == "acc-1"
        assert rec["fiscal_period"] == "FY2026"
        assert rec["filed_at"] is not None


class TestNewsNormalization:
    def test_valid_article(self):
        n = Normalizer()
        rec, rep = n.normalize_news(
            {"headline": "Big news", "url": "https://example.com/a",
             "published_at": "2026-12-19T08:00:00+00:00",
             "retrieved_at": "2026-12-19T08:05:00+00:00",
             "excerpt": "short"},
            provider_id="rss_news",
        )
        assert rep.ok
        assert rec["published_at"] < rec["retrieved_at"]

    def test_missing_headline_fails(self):
        n = Normalizer()
        _, rep = n.normalize_news(
            {"url": "https://x.com", "published_at": "2026-12-19T08:00:00Z",
             "retrieved_at": "2026-12-19T08:05:00Z"},
            provider_id="m",
        )
        assert not rep.ok

    def test_non_http_url_fails(self):
        n = Normalizer()
        _, rep = n.normalize_news(
            {"headline": "x", "url": "javascript:alert(1)",
             "published_at": "2026-12-19T08:00:00Z",
             "retrieved_at": "2026-12-19T08:05:00Z"},
            provider_id="m",
        )
        assert not rep.ok

    def test_excerpt_capped_full_text_not_required(self):
        n = Normalizer()
        rec, _ = n.normalize_news(
            {"headline": "x", "url": "https://a.b/c",
             "published_at": "2026-12-19T08:00:00Z",
             "retrieved_at": "2026-12-19T08:05:00Z",
             "excerpt": "y" * 5000},
            provider_id="m",
        )
        assert len(rec["excerpt"]) <= 1000


class TestMacroObservation:
    def test_missing_value_is_none_not_zero(self):
        n = Normalizer()
        rec, rep = n.normalize_observation(
            {"series_id": "USA.NY.GDP", "period": "2024", "value": None},
            provider_id="worldbank",
        )
        assert rep.ok
        assert rec["value"] is None

    def test_release_and_revision_dates_preserved(self):
        n = Normalizer()
        rec, _ = n.normalize_observation(
            {"series_id": "s", "period": "2024", "value": "1.5",
             "release_date": "2025-06-01",
             "revision_date": "2025-09-01"},
            provider_id="ecb",
        )
        assert rec["release_date"].isoformat() == "2025-06-01"
        assert rec["revision_date"].isoformat() == "2025-09-01"

    def test_bad_period_shape_fails(self):
        n = Normalizer()
        _, rep = n.normalize_observation(
            {"series_id": "s", "period": "not-a-period", "value": "1"},
            provider_id="m",
        )
        assert not rep.ok


class TestOutliers:
    def test_outlier_flagged_not_rewritten(self):
        assert detect_outlier(
            Decimal("200"), [Decimal("100")], max_relative_change=0.5
        ) is True

    def test_normal_change_ok(self):
        assert detect_outlier(
            Decimal("101"), [Decimal("100")], max_relative_change=0.5
        ) is False

    def test_no_previous_no_flag(self):
        assert detect_outlier(Decimal("1"), []) is False
