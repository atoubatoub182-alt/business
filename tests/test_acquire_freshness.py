"""Group 5: freshness policies — thresholds, eligibility, stale
detection, refresh gaps, persistence round-trip."""

from __future__ import annotations

from omar_acquire.freshness import FreshnessPolicy, FreshnessTracker
from omar_acquire.types import DataCategory


class TestPolicies:
    def test_default_policy_per_category(self):
        ft = FreshnessTracker()
        p = ft.policy(DataCategory.MARKET_DATA)
        assert p.max_age_seconds > 0
        assert p.refresh_gap_seconds >= 0
        assert p.category is DataCategory.MARKET_DATA

    def test_categories_have_distinct_thresholds(self):
        ft = FreshnessTracker()
        mkt = ft.policy(DataCategory.MARKET_DATA).max_age_seconds
        macro = ft.policy(DataCategory.MACRO).max_age_seconds
        assert macro > mkt  # macro data is allowed to be older

    def test_policy_overrides(self):
        ft = FreshnessTracker()
        ft.set_policy(FreshnessPolicy.for_category(
            DataCategory.NEWS, {"max_age_seconds": 60.0}
        ))
        assert ft.policy(DataCategory.NEWS).max_age_seconds == 60.0


class TestShouldRefresh:
    def test_never_fetched_is_refreshable(self):
        ft = FreshnessTracker()
        key = FreshnessTracker.make_key(DataCategory.MARKET_DATA, "x")
        assert ft.should_refresh(key, category=DataCategory.MARKET_DATA)

    def test_fresh_success_not_refreshed(self):
        ft = FreshnessTracker()
        key = FreshnessTracker.make_key(DataCategory.MARKET_DATA, "x")
        ft.record_success(key)
        assert not ft.should_refresh(key, category=DataCategory.MARKET_DATA)

    def test_force_overrides_freshness(self):
        ft = FreshnessTracker()
        key = FreshnessTracker.make_key(DataCategory.MARKET_DATA, "x")
        ft.record_success(key)
        assert ft.should_refresh(
            key, category=DataCategory.MARKET_DATA, force=True
        )

    def test_old_success_refreshed(self):
        ft = FreshnessTracker(clock=lambda: 10_000_000.0)
        key = FreshnessTracker.make_key(DataCategory.MARKET_DATA, "x")
        ft.record_success(key)
        # age the state beyond max_age
        st = ft.state(key)
        st.last_success_at = 10_000_000.0 - 100_000.0
        assert ft.should_refresh(key, category=DataCategory.MARKET_DATA)

    def test_refresh_gap_blocks_immediate_refetch(self):
        ft = FreshnessTracker(clock=lambda: 1_000.0)
        key = FreshnessTracker.make_key(DataCategory.MARKET_DATA, "x")
        st = ft.state(key)
        st.last_success_at = 0.0  # stale
        ft.arm_refresh_gap(key, category=DataCategory.MARKET_DATA)
        # gap armed at now + max_age(refresh gap) -> not yet eligible
        assert not ft.should_refresh(key, category=DataCategory.MARKET_DATA)

    def test_next_eligible_after_gap(self):
        t = [1_000.0]
        ft = FreshnessTracker(clock=lambda: t[0])
        key = FreshnessTracker.make_key(DataCategory.NEWS, "feed")
        ft.arm_refresh_gap(key, category=DataCategory.NEWS)
        assert ft.next_eligible(key, category=DataCategory.NEWS) == (
            1_000.0 + ft.policy(DataCategory.NEWS).refresh_gap_seconds
        )
        t[0] += ft.policy(DataCategory.NEWS).refresh_gap_seconds + 1
        st = ft.state(key)
        st.last_success_at = 0.0
        assert ft.should_refresh(key, category=DataCategory.NEWS)


class TestStateRecording:
    def test_record_attempt_then_success(self):
        ft = FreshnessTracker()
        key = FreshnessTracker.make_key(DataCategory.MACRO, "wb")
        ft.record_attempt(key, status="error", error="boom")
        st = ft.state(key)
        assert st.last_status == "error"
        assert st.last_error == "boom"
        ft.record_success(key, newest_record_ts=123.0)
        assert st.last_status == "ok"
        assert st.last_record_ts == 123.0

    def test_stale_keys_listing(self):
        ft = FreshnessTracker(clock=lambda: 0.0)
        key = FreshnessTracker.make_key(DataCategory.MARKET_DATA, "x")
        ft.record_success(key)
        # success at t=0; now huge -> stale
        ft2 = FreshnessTracker(clock=lambda: 10_000_000.0)
        ft2.record_success(key)
        st = ft2.state(key)
        st.last_success_at = 10_000_000.0 - 999_999.0
        keys = ft2.stale_keys()
        assert (key, DataCategory.MARKET_DATA) in keys

    def test_mark_stale(self):
        ft = FreshnessTracker()
        key = FreshnessTracker.make_key(DataCategory.FILINGS, "sec")
        ft.mark_stale(key)
        assert ft.state(key).last_status == "stale"

    def test_as_dict_roundtrip(self):
        ft = FreshnessTracker()
        key = FreshnessTracker.make_key(DataCategory.NEWS, "n")
        ft.record_success(key, newest_record_ts=5.0)
        d = ft.state(key).as_dict()
        assert d["last_status"] == "ok"
        assert d["last_record_ts"] == 5.0

    def test_make_key_format(self):
        assert FreshnessTracker.make_key(
            DataCategory.MARKET_DATA, "equity:NASDAQ:AAPL"
        ) == "market_data:equity:NASDAQ:AAPL"
