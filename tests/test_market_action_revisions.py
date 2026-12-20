"""Point-in-time observation contract; not an end-to-end backtest claim."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from phase3_utils import make_qstack, service
from omar_finance.errors import MarketDataError

IID = 'equity:XNAS:NVDA'

@pytest.fixture
def stack(tmp_path):
    engine, _ = make_qstack(tmp_path, ('data', 'finance', 'market'))
    yield engine
    engine.stop()


def iso(t):
    return t.isoformat(timespec='microseconds')


def test_as_of_respects_publication_availability_ingestion_and_revisions(stack):
    svc = service(stack, 'market.actions')
    now = datetime.now(timezone.utc)
    base = dict(instrument_id=IID, provider_id='provider-a', source_ref='filing-1',
                event_id='event-1', action_type='split', effective_at=iso(now + timedelta(days=2)))
    before = now - timedelta(seconds=10)
    first = svc.record_revision(**base, revision_number=1, ratio=2,
                                published_at=iso(now - timedelta(days=1)), available_at=iso(now - timedelta(days=1)))
    second = svc.record_revision(**{**base, 'source_ref': 'correction', 'effective_at': iso(now - timedelta(days=1))}, revision_number=2, ratio=3,
                                 published_at=iso(now + timedelta(days=1)), available_at=iso(now + timedelta(days=1)))
    assert svc.revisions_as_of(IID, at=iso(before)) == []  # source was available, system had not ingested
    known = svc.revisions_as_of(IID, at=iso(now + timedelta(minutes=1)))
    assert [x.revision_id for x in known] == [first.revision_id]
    future = svc.revisions_as_of(IID, at=iso(now + timedelta(days=3)))
    assert [x.revision_id for x in future] == [second.revision_id]
    assert known[0].ratio == 2 and future[0].ratio == 3
    assert known[0].effective_at != second.effective_at  # backdated correction is not applied early


def test_source_disagreement_remains_visible_and_duplicate_conflict_rejected(stack):
    svc = service(stack, 'market.actions')
    now = datetime.now(timezone.utc)
    common = dict(instrument_id=IID, event_id='event', revision_number=1, action_type='dividend',
                  effective_at=iso(now + timedelta(days=2)), published_at=iso(now - timedelta(days=1)),
                  available_at=iso(now - timedelta(days=1)), amount=1, currency='USD', source_ref='filing')
    a = svc.record_revision(provider_id='a', **common)
    assert svc.record_revision(provider_id='a', **common) == a
    svc.record_revision(provider_id='b', **{**common, 'amount': 2})
    assert len(svc.revisions_as_of(IID, at=iso(now + timedelta(minutes=1)))) == 2
    with pytest.raises(MarketDataError, match='conflicting content'):
        svc.record_revision(provider_id='a', **{**common, 'amount': 3})


def test_missing_timezone_invalid_order_and_missing_prior_fail(stack):
    svc = service(stack, 'market.actions')
    now = datetime.now(timezone.utc)
    args = dict(instrument_id=IID, provider_id='a', source_ref='filing', event_id='event',
                revision_number=1, action_type='split', effective_at=iso(now),
                published_at=iso(now), available_at=iso(now), ratio=2)
    with pytest.raises(MarketDataError, match='timezone-aware'):
        svc.record_revision(**{**args, 'available_at': '2025-01-01T00:00:00'})
    with pytest.raises(MarketDataError, match='must not precede'):
        svc.record_revision(**{**args, 'available_at': iso(now - timedelta(days=1))})
    with pytest.raises(MarketDataError, match='previous'):
        svc.record_revision(**{**args, 'revision_number': 2})


def test_history_survives_restart_and_offsets_are_normalized(tmp_path):
    from omar_market.store import MarketStore
    from omar_market.actions import CorporateActionService
    engine, modules = make_qstack(tmp_path, ('data', 'finance', 'market'))
    svc = service(engine, 'market.actions')
    first = svc.record_revision(instrument_id=IID, provider_id='p', source_ref='source',
                                event_id='e', revision_number=1, action_type='split', ratio=2,
                                effective_at='2025-06-01T12:00:00+02:00',
                                published_at='2025-05-01T12:00:00+02:00',
                                available_at='2025-05-01T13:00:00+02:00')
    # Two namespaces use the same logical identifiers without colliding.
    other = CorporateActionService(MarketStore(modules['data'].repositories, namespace='alternate'))
    other_revision = other.record_revision(instrument_id=IID, provider_id='p', source_ref='source',
                                event_id='e', revision_number=1, action_type='split', ratio=3,
                                effective_at='2025-06-01T12:00:00+02:00',
                                published_at='2025-05-01T12:00:00+02:00',
                                available_at='2025-05-01T13:00:00+02:00')
    assert first.revision_id != other_revision.revision_id
    assert first.effective_at == '2025-06-01T10:00:00.000000+00:00'
    engine.stop()
    engine, _ = make_qstack(tmp_path, ('data', 'finance', 'market'))
    try:
        results = service(engine, 'market.actions').revisions_as_of(IID, at='2099-01-01T00:00:00Z')
        assert len(results) == 1 and results[0] == first
    finally:
        engine.stop()
