"""Financial-domain validators: checks + comparability decisions."""

from __future__ import annotations

from datetime import datetime, timezone

from omar_evidence import EvidenceType, default_validators
from omar_evidence.models import EvidenceRecord, fingerprint_for

UTC = timezone.utc
NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def ev(evidence_id: str, etype: EvidenceType, payload: dict, **kw) -> EvidenceRecord:
    base = dict(
        evidence_id=evidence_id,
        evidence_type=etype,
        source_id="s",
        acquired_at=NOW,
        fingerprint=fingerprint_for(
            etype, str(kw.get("instrument_id") or ""),
            str(payload.get("metric") or ""),
            payload.get("value"),
            payload.get("period") or kw.get("reporting_period")),
        payload=payload,
        published_at=NOW,
    )
    base.update(kw)
    return EvidenceRecord(**base)


def test_market_validator_issues():
    reg = default_validators()
    bad = ev("e1", EvidenceType.MARKET_OBSERVATION,
             {"close": "10"})  # no ts, no instrument
    issues = reg.validate(bad)
    codes = {i["code"] for i in issues}
    assert "missing_field" in codes
    assert "missing_instrument" in codes
    good = ev("e2", EvidenceType.MARKET_OBSERVATION,
              {"close": "10", "ts": "2026-12-17T21:00:00+00:00",
               "latency": "delayed", "adjusted": False},
              instrument_id="equity:NASDAQ:AAPL", currency="USD")
    assert reg.validate(good) == []


def test_market_bad_latency_label_flagged():
    reg = default_validators()
    rec = ev("e3", EvidenceType.MARKET_OBSERVATION,
             {"close": "10", "ts": "x", "latency": "instant-ish"},
             instrument_id="equity:NASDAQ:AAPL")
    codes = {i["code"] for i in reg.validate(rec)}
    assert "bad_latency_label" in codes


def test_fundamentals_missing_value_and_zero_without_basis():
    reg = default_validators()
    missing = ev("f1", EvidenceType.FINANCIAL_STATEMENT,
                 {"metric": "revenue"},
                 reporting_period="FY2025", currency="USD")
    codes = {i["code"] for i in reg.validate(missing)}
    assert "missing_value" in codes
    zero = ev("f2", EvidenceType.FINANCIAL_STATEMENT,
              {"metric": "revenue", "value": 0},
              reporting_period="FY2025", currency="USD")
    codes = {i["code"] for i in reg.validate(zero)}
    assert "zero_without_basis" in codes
    explicit = ev("f3", EvidenceType.FINANCIAL_STATEMENT,
                  {"metric": "revenue", "value": 0,
                   "explicit_zero": True},
                  reporting_period="FY2025", currency="USD")
    assert "zero_without_basis" not in {
        i["code"] for i in reg.validate(explicit)}


def test_macro_requires_identity():
    reg = default_validators()
    bad = ev("m1", EvidenceType.ECONOMIC_INDICATOR, {"value": "2.4"})
    codes = {i["code"] for i in reg.validate(bad)}
    assert {"missing_indicator", "missing_region"} <= codes


def test_news_rejects_full_text():
    reg = default_validators()
    bad = ev("n1", EvidenceType.NEWS_METADATA,
             {"headline": "H", "full_text": "entire article…"},
             published_at=NOW)
    codes = {i["code"] for i in reg.validate(bad)}
    assert "full_text_present" in codes


def test_shariah_screening_needs_methodology():
    reg = default_validators()
    bad = ev("s1", EvidenceType.DERIVED_CALCULATION,
             {"screening": True, "result": "pass"})
    codes = {i["code"] for i in reg.validate(bad)}
    assert "missing_methodology" in codes
    assert "missing_methodology_version" in codes
    good = ev("s2", EvidenceType.DERIVED_CALCULATION,
              {"screening": True, "result": "pass",
               "methodology": "AAOIFI", "methodology_version": "2023",
               "basis": {"debt_ratio": "0.28"},
               "net_income": None})
    issues = reg.validate(good)
    # null financials warn (never silently zero) but pass structure
    assert all(i["code"] != "missing_methodology" for i in issues)


# -- comparability ----------------------------------------------------------

def test_currency_mismatch_not_comparable():
    reg = default_validators()
    a = ev("a", EvidenceType.FINANCIAL_STATEMENT,
           {"metric": "revenue", "value": "100", "period": "FY2025"},
           currency="USD", reporting_period="FY2025")
    b = ev("b", EvidenceType.FINANCIAL_STATEMENT,
           {"metric": "revenue", "value": "92", "period": "FY2025"},
           currency="EUR", reporting_period="FY2025")
    res = reg.comparability(a, b)
    assert not res.comparable
    assert res.factors["currency"] == ["USD", "EUR"]


def test_period_mismatch_not_comparable():
    reg = default_validators()
    a = ev("a", EvidenceType.FINANCIAL_STATEMENT,
           {"metric": "revenue", "value": "100"},
           currency="USD", reporting_period="FY2025")
    b = ev("b", EvidenceType.FINANCIAL_STATEMENT,
           {"metric": "revenue", "value": "90"},
           currency="USD", reporting_period="FY2024")
    res = reg.comparability(a, b)
    assert not res.comparable


def test_accounting_basis_unknown_is_unknown_state():
    reg = default_validators()
    a = ev("a", EvidenceType.FINANCIAL_STATEMENT,
           {"metric": "revenue", "value": "100", "period": "FY2025"},
           currency="USD", reporting_period="FY2025")
    b = ev("b", EvidenceType.FINANCIAL_STATEMENT,
           {"metric": "revenue", "value": "100", "period": "FY2025",
            "accounting_basis": "ifrs"},
           currency="USD", reporting_period="FY2025")
    res = reg.comparability(a, b)
    assert res.state.value == "unknown"
    assert not res.comparable  # unknown never triggers conflicts


def test_adjusted_flag_blocks_comparability():
    reg = default_validators()
    payload = {"close": "100", "ts": "2026-12-17T21:00:00+00:00",
               "interval": "1d"}
    a = ev("a", EvidenceType.MARKET_OBSERVATION,
           dict(payload, adjusted=False),
           instrument_id="equity:NASDAQ:AAPL", currency="USD")
    b = ev("b", EvidenceType.MARKET_OBSERVATION,
           dict(payload, adjusted=True),
           instrument_id="equity:NASDAQ:AAPL", currency="USD")
    res = reg.comparability(a, b)
    assert not res.comparable
    assert res.factors["adjusted"] == [False, True]


def test_interval_mismatch_not_comparable():
    reg = default_validators()
    a = ev("a", EvidenceType.MARKET_OBSERVATION,
           {"close": "100", "ts": "2026-12-17T21:00:00+00:00",
            "interval": "1d", "adjusted": False},
           instrument_id="equity:NASDAQ:AAPL", currency="USD")
    b = ev("b", EvidenceType.MARKET_OBSERVATION,
           {"close": "100", "ts": "2026-12-17T21:00:00+00:00",
            "interval": "1m", "adjusted": False},
           instrument_id="equity:NASDAQ:AAPL", currency="USD")
    res = reg.comparability(a, b)
    assert not res.comparable


def test_identical_slot_comparable(tmp_path=None):
    reg = default_validators()
    payload = {"close": "100", "ts": "2026-12-17T21:00:00+00:00",
               "interval": "1d", "adjusted": False}
    kw = dict(instrument_id="equity:NASDAQ:AAPL", currency="USD")
    a = ev("a", EvidenceType.MARKET_OBSERVATION, dict(payload), **kw)
    b = ev("b", EvidenceType.MARKET_OBSERVATION, dict(payload), **kw)
    res = reg.comparability(a, b)
    assert res.comparable


def test_different_evidence_types_not_comparable():
    reg = default_validators()
    a = ev("a", EvidenceType.MARKET_OBSERVATION,
           {"close": "1", "ts": "x"},
           instrument_id="i", currency="USD")
    b = ev("b", EvidenceType.NEWS_METADATA,
           {"headline": "h"}, published_at=NOW)
    res = reg.comparability(a, b)
    assert not res.comparable
    assert res.reasons


def test_shariah_methodology_mismatch_not_comparable():
    reg = default_validators()
    a = ev("a", EvidenceType.DERIVED_CALCULATION,
           {"screening": True, "methodology": "AAOIFI",
            "methodology_version": "2023", "metric": "screen",
            "value": "pass"})
    b = ev("b", EvidenceType.DERIVED_CALCULATION,
           {"screening": True, "methodology": "internal",
            "methodology_version": "2024", "metric": "screen",
            "value": "fail"})
    res = reg.comparability(a, b)
    assert not res.comparable
    assert "methodolog" in str(res.reasons)
