"""The pattern server status block and its hold summary."""

import pytest

import community_hold
import community_status
from database import Database

FUTURE = '2099-01-01T00:00:00Z'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    community_status.reset_cache()
    yield instance
    community_status.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]


@pytest.mark.parametrize('consent', [None, 'neither'])
def test_block_is_null_without_receiving(db, consent):
    if consent:
        db.set_setting('community_consent', consent, is_default=False)
    assert community_status.status_block(db) is None and community_status.hold_summary(db) is None


def test_block_reports_state(db):
    db.set_setting('community_consent', 'contribute', is_default=False)
    db.set_setting('community_server_reachable', '1', is_default=False)
    db.set_setting('community_server_checked_at', '2026-12-03T10:00:00Z', is_default=False)
    db.set_setting('community_sync_last_success_at', '2026-12-03T10:00:00Z', is_default=False)
    db.set_setting('community_sync_last_changed', '12', is_default=False)
    db.enqueue_outbox('vote', '{"vote": "up"}', community_id='a1b2c3d4-0000-4000-8000-000000000001')
    community_hold.record_hold(db, FUTURE)
    block = community_status.status_block(db)
    assert block == {
        'mode': 'contribute', 'reachable': True, 'checkedAt': '2026-12-03T10:00:00Z',
        'lastSuccessAt': '2026-12-03T10:00:00Z', 'lastChanged': 12, 'holdUntil': FUTURE,
        'holdSince': block['holdSince'], 'outboxCount': 1, 'contractCompatible': None, 'writesPaused': False,
    }
    assert block['holdSince'] and community_status.hold_summary(db) == {'holdUntil': FUTURE, 'holdSince': block['holdSince']}


def test_unknown_reachability_reads_null_and_failure_false(db):
    db.set_setting('community_consent', 'receive', is_default=False)
    assert community_status.status_block(db)['reachable'] is None
    community_status.reset_cache()
    db.set_setting('community_server_reachable', '0', is_default=False)
    assert community_status.status_block(db)['reachable'] is False


def test_hold_summary_is_null_without_an_active_hold(db):
    db.set_setting('community_consent', 'receive', is_default=False)
    community_hold.record_hold(db, '2000-01-01T00:00:00Z')
    assert community_status.hold_summary(db) is None


def test_block_is_cached_for_a_short_time(db):
    db.set_setting('community_consent', 'receive', is_default=False)
    first = community_status.status_block(db)
    db.set_setting('community_server_reachable', '0', is_default=False)
    assert community_status.status_block(db) is first
    community_status.reset_cache()
    assert community_status.status_block(db)['reachable'] is False


def test_a_failing_read_returns_none_and_never_raises(db, monkeypatch):
    db.set_setting('community_consent', 'receive', is_default=False)

    def boom():
        raise RuntimeError('db locked')

    monkeypatch.setattr(db, 'count_pending_outbox', boom)
    assert community_status.status_block(db) is None
