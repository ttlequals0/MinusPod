"""The AdSieve outbox sender: outcomes, holds, backoff, consent and the never-block rule."""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

import community_consent
import community_hold
import community_outbox as outbox
import rate_limit_hold
from community_client import Result
from tests.unit.test_community_sync_engine import page
from tests.unit.community_submit_support import close_db, make_db
from utils.time import utc_now_iso

INSTANCE_ID = 'ab' * 32
CID = '11111111-1111-4111-8111-111111111111'
FUTURE = '2099-01-01T00:00:00Z'


@pytest.fixture
def db(tmp_path, monkeypatch):
    instance = make_db(tmp_path, monkeypatch, tag='outbox')
    yield instance
    close_db()


@pytest.fixture(autouse=True)
def _join_outbox_threads():
    yield
    for thread in threading.enumerate():
        if thread.name == 'adsieve-outbox':
            thread.join(timeout=10)


class FakeClient:
    """Answers writes from a queue of Results and records every call."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def _next(self):
        return self.answers.pop(0) if self.answers else Result('ok', 200, {'vote': 'up'})

    def vote(self, base_url, instance_id, community_id, body):
        self.calls.append(('vote', base_url, instance_id, community_id, body))
        return self._next()

    def submit_pattern(self, base_url, instance_id, body):
        self.calls.append(('submit', base_url, instance_id, None, body))
        return self._next()

    def get_changes(self, base_url, since):
        self.calls.append(('changes', base_url, None, None, since))
        return page([], next_=5)

    def get_ad_scopes(self, base_url):
        return Result('unavailable', 503, None, None, 'down')

    def get_shows(self, base_url, prefix):
        return Result('unavailable', 503, None, None, 'down')


def queue_vote(db, vote='up', community_id=CID):
    return db.enqueue_outbox('vote', json.dumps({'vote': vote}), community_id=community_id)


def row(db, outbox_id):
    return db.list_outbox(ids=[outbox_id])[0]


def test_vote_sent_and_marked_done(db):
    oid = queue_vote(db)
    client = FakeClient(Result('ok', 200, {'community_id': CID, 'vote': 'up', 'withdrawn': False}))
    summary = outbox.drain(db, client=client)
    assert summary == {'sent': 1, 'failed': 0, 'deferred': 0}
    assert client.calls[0][2] == INSTANCE_ID and client.calls[0][3] == CID and client.calls[0][4] == {'vote': 'up'}
    stored = row(db, oid)
    assert stored['status'] == 'done'
    assert json.loads(stored['result'])['vote'] == 'up'
    assert db.get_setting('community_server_reachable') == '1'


@pytest.mark.parametrize('answer,expected', [
    (Result('ok', 200, {'vote': 'up'}), '1'),
    (Result('error', 200, None, None, 'malformed response'), None),
    (Result('unavailable', 503, None, None, 'down'), '0'),
    (Result('error', None, None, None, 'request failed: ConnectTimeout'), '0'),
    (Result('rate_limited', 429, {'code': 'rate_limited'}, FUTURE, 'rate_limited'), None),
    (Result('not_found', 404, None, None, 'not_found'), None),
    (Result('refused', 400, None, None, 'invalid_request'), None),
    (Result('rejected', 422, None, None, 'invalid'), None),
    (Result('error', 401, None, None, 'HTTP 401'), None),
])
def test_reachability_follows_whether_the_server_completed_or_failed(db, answer, expected):
    start = '1' if expected == '0' else '0'
    db.set_setting('community_server_reachable', start, is_default=False)
    queue_vote(db)
    outbox.drain(db, client=FakeClient(answer))
    assert db.get_setting('community_server_reachable') == (expected or start)
    assert (db.get_setting('community_server_checked_at') is None) is (expected is None)


def test_429_records_hold_and_keeps_item(db):
    first, second = queue_vote(db), queue_vote(db, community_id='22222222-2222-4222-8222-222222222222')
    client = FakeClient(Result('rate_limited', 429, {'code': 'rate_limited'}, FUTURE, 'rate_limited'))
    summary = outbox.drain(db, client=client)
    assert summary['deferred'] == 1 and len(client.calls) == 1
    assert community_hold.active_hold(db)[0] == FUTURE
    held = row(db, first)
    assert held['status'] == 'pending' and held['next_attempt_at'] == FUTURE
    assert row(db, second)['status'] == 'pending' and row(db, second)['attempts'] == 0
    assert rate_limit_hold.get_any_active_hold(db) == (None, None)


@pytest.mark.real_background('outbox_tick')
def test_no_send_while_hold_active(db):
    queue_vote(db)
    community_hold.record_hold(db, FUTURE)
    client = FakeClient()
    assert outbox.drain(db, client=client) == {'sent': 0, 'failed': 0, 'deferred': 0}
    outbox.outbox_tick(db, client=client)
    assert client.calls == [] and db.count_pending_outbox() == 1


def test_outage_backoff(db):
    oid = queue_vote(db)
    delays = []
    for _ in range(7):
        db.finish_outbox(oid, 'pending', next_attempt_at='2000-01-01T00:00:00Z')
        before = datetime.now(timezone.utc)
        outbox.drain(db, client=FakeClient(Result('unavailable', 503, None, None, 'down')))
        stored = row(db, oid)
        retry = datetime.strptime(stored['next_attempt_at'], '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
        delays.append(round((retry - before).total_seconds() / 60))
        assert stored['status'] == 'pending'
    assert delays == [1, 5, 30, 120, 360, 360, 360]
    assert db.get_setting('community_server_reachable') == '0'


def test_error_status_also_backs_off_and_stops_the_drain(db):
    queue_vote(db)
    queue_vote(db, community_id='22222222-2222-4222-8222-222222222222')
    client = FakeClient(Result('error', None, None, None, 'request failed: ConnectionError'))
    outbox.drain(db, client=client)
    assert len(client.calls) == 1


def test_rejected_submit_marked_failed_with_reasons(db):
    oid = db.enqueue_outbox('submit', json.dumps({'text_template': 'x'}), pattern_id=4)
    reasons = [{'code': 'text_length', 'message': 'too short'}]
    client = FakeClient(Result('rejected', 422, {'code': 'rejected', 'reasons': reasons}, None, 'rejected: no'))
    summary = outbox.drain(db, client=client)
    stored = row(db, oid)
    assert summary['failed'] == 1 and stored['status'] == 'failed'
    assert json.loads(stored['result'])['reasons'] == reasons


def test_vote_for_an_unknown_pattern_fails_and_marks_the_row(db):
    pid = db.create_ad_pattern(scope='global', text_template='this pattern text is long enough for the test row',
                               source='community', community_id=CID)
    oid = queue_vote(db)
    outbox.drain(db, client=FakeClient(Result('not_found', 404, {'code': 'not_found'}, None, 'not_found')))
    assert row(db, oid)['status'] == 'failed'
    assert db.get_ad_pattern_by_id(pid)['community_removal_reason'] == 'other'


@pytest.mark.real_background('outbox_tick')
@pytest.mark.parametrize('consent', ['receive', 'neither', None])
def test_no_send_without_contribute(db, consent):
    queue_vote(db)
    if consent is None:
        db.clear_setting('community_consent')
    else:
        db.set_setting('community_consent', consent, is_default=False)
    client = FakeClient()
    outbox.drain(db, client=client)
    outbox.outbox_tick(db, client=client)
    assert client.calls == [] and db.count_pending_outbox() == 1


def test_no_send_without_an_instance_id(db):
    queue_vote(db)
    db.clear_secret(community_consent.INSTANCE_ID_KEY)
    client = FakeClient()
    outbox.drain(db, client=client)
    assert client.calls == []


def test_body_never_contains_instance_id(db):
    oid = queue_vote(db)
    outbox.drain(db, client=FakeClient(Result('ok', 200, {'vote': 'up'})))
    stored = row(db, oid)
    assert INSTANCE_ID not in json.dumps(stored)
    assert INSTANCE_ID not in db.get_setting(community_consent.INSTANCE_ID_KEY)


def test_a_submit_runs_one_delta_sync_first(db):
    db.enqueue_outbox('submit', json.dumps({'text_template': 'x'}), pattern_id=1)
    db.enqueue_outbox('submit', json.dumps({'text_template': 'y'}), pattern_id=2)
    client = FakeClient(Result('created', 201, {'result': 'created', 'community_id': CID}),
                        Result('duplicate', 200, {'result': 'duplicate', 'community_id': CID}))
    outbox.drain(db, client=client)
    kinds = [call[0] for call in client.calls]
    assert kinds == ['changes', 'submit', 'submit']


def test_a_row_queued_with_sponsor_tags_is_sent_without_them_and_stays_stored_as_queued(db):
    stored_body = json.dumps({'text_template': 'x', 'sponsor': 'Acme', 'sponsor_tags': ['business']})
    oid = db.enqueue_outbox('submit', stored_body, pattern_id=1)
    client = FakeClient(Result('created', 201, {'result': 'created', 'community_id': CID}))
    outbox.drain(db, client=client)
    sent = [call[4] for call in client.calls if call[0] == 'submit'][0]
    assert sent == {'text_template': 'x', 'sponsor': 'Acme'}
    assert json.loads(row(db, oid)['body'])['sponsor_tags'] == ['business']


@pytest.mark.parametrize('change', ['consent', 'server', 'identity', 'hold'])
def test_presend_sync_rechecks_permission_and_destination(db, monkeypatch, change):
    oid = db.enqueue_outbox('submit', json.dumps({'text_template': 'x'}), pattern_id=1)
    client = FakeClient()

    def during_sync(base, since):
        if change == 'consent':
            community_consent.apply_consent(db, 'receive')
        elif change == 'server':
            community_consent.save_server_url(db, 'https://other.example.com')
        elif change == 'identity':
            community_consent.store_instance_id(db, 'cd' * 32)
        else:
            community_hold.record_hold(db, FUTURE)
        return page([], next_=5)

    monkeypatch.setattr(client, 'get_changes', during_sync)
    assert outbox.drain(db, client=client)['sent'] == 0
    assert client.calls == []
    if change in ('consent', 'server'):
        assert db.list_outbox(ids=[oid]) == []
    else:
        assert row(db, oid)['status'] == 'pending' and row(db, oid)['attempts'] == 0


def test_drain_never_raises(db):
    queue_vote(db)

    class Exploding:
        def vote(self, *args):
            raise ConnectionError('boom')

    assert outbox.drain(db, client=Exploding())['sent'] == 0


def test_finished_rows_are_pruned_after_thirty_days(db):
    old, fresh = queue_vote(db), queue_vote(db, community_id='22222222-2222-4222-8222-222222222222')
    db.finish_outbox(old, 'done')
    db.finish_outbox(fresh, 'done')
    stale = (datetime.now(timezone.utc) - timedelta(days=31)).strftime('%Y-%m-%dT%H:%M:%SZ')
    with db.transaction() as conn:
        conn.execute('UPDATE community_outbox SET updated_at = ? WHERE id = ?', (stale, old))
    outbox.drain(db, client=FakeClient())
    assert [r['id'] for r in db.list_outbox()] == [fresh]


def test_stranded_sending_rows_return_to_pending(db):
    oid = queue_vote(db)
    db.claim_due_outbox('2999-01-01T00:00:00Z', 5)
    assert row(db, oid)['status'] == 'sending'
    outbox.release_stranded(db)
    assert row(db, oid)['status'] == 'pending'


class Hanging(FakeClient):
    def __init__(self):
        super().__init__()
        self.gate = threading.Event()

    def vote(self, base_url, instance_id, community_id, body):
        self.gate.wait(5)
        return super().vote(base_url, instance_id, community_id, body)


@pytest.mark.real_background('outbox_tick')
def test_tick_returns_immediately(db):
    queue_vote(db)
    client = Hanging()
    started = time.monotonic()
    outbox.outbox_tick(db, client=client)
    assert time.monotonic() - started < 0.5
    outbox.outbox_tick(db, client=client)  # a second tick while one runs is a no-op
    client.gate.set()
    for thread in threading.enumerate():
        if thread.name == 'adsieve-outbox':
            thread.join(timeout=10)
    assert len(client.calls) == 1 and db.count_pending_outbox() == 0


def test_requeue_after_a_settings_change_keeps_the_attempt_count(db, monkeypatch):
    oid = db.enqueue_outbox('submit', json.dumps({'text_template': 'x'}), pattern_id=1)
    db.get_connection().execute('UPDATE community_outbox SET attempts = 2 WHERE id = ?', (oid,))
    db.get_connection().commit()
    client = FakeClient()
    def during_sync(base, since):
        community_hold.record_hold(db, FUTURE)
        return page([], next_=5)

    monkeypatch.setattr(client, 'get_changes', during_sync)
    outbox.drain(db, client=client)
    assert row(db, oid)['status'] == 'pending' and row(db, oid)['attempts'] == 2


def test_row_deleted_during_a_send_is_not_resurrected(db):
    oid = queue_vote(db)
    client = FakeClient()

    def vote(base, instance_id, community_id, body):
        community_consent.apply_consent(db, 'receive')
        return Result('ok', 200, {'vote': 'up'})

    client.vote = vote
    assert outbox.drain(db, client=client)['failed'] == 0
    assert db.list_outbox(ids=[oid]) == []


@pytest.mark.parametrize('change', ['consent', 'server', 'identity'])
def test_vote_is_not_sent_when_settings_change_between_claim_and_send(db, monkeypatch, change):
    oid = queue_vote(db)
    client = FakeClient()
    real = db.claim_due_outbox

    def claim(now, limit):
        claimed = real(now, limit)
        if change == 'consent':
            community_consent.apply_consent(db, 'receive')
        elif change == 'server':
            community_consent.save_server_url(db, 'https://other.example.com')
        else:
            community_consent.store_instance_id(db, 'cd' * 32)
        return claimed

    monkeypatch.setattr(db, 'claim_due_outbox', claim)
    assert outbox.drain(db, client=client)['sent'] == 0
    assert client.calls == []
    if change == 'identity':
        assert row(db, oid)['status'] == 'pending' and row(db, oid)['attempts'] == 0
    else:
        assert db.list_outbox(ids=[oid]) == []


def test_a_secret_read_failing_after_the_claim_releases_the_row(db, monkeypatch, caplog):
    oid = queue_vote(db)
    real = db.claim_due_outbox
    claimed = []

    def claim(now, limit):
        claimed.extend(real(now, limit))
        monkeypatch.setattr(db, 'get_secret', lambda key: (_ for _ in ()).throw(RuntimeError(INSTANCE_ID)))
        return claimed

    monkeypatch.setattr(db, 'claim_due_outbox', claim)
    caplog.set_level('DEBUG')
    outbox.drain(db, client=FakeClient())
    assert row(db, oid)['status'] == 'pending' and row(db, oid)['attempts'] == 0
    assert INSTANCE_ID not in caplog.text


def test_an_exception_inside_the_send_backs_the_row_off(db, caplog):
    oid = queue_vote(db)

    class Exploding(FakeClient):
        def vote(self, *args):
            raise ConnectionError(INSTANCE_ID)

    caplog.set_level('DEBUG')
    outbox.drain(db, client=Exploding())
    saved = row(db, oid)
    assert saved['status'] == 'pending' and saved['attempts'] == 1
    assert saved['next_attempt_at'] and saved['next_attempt_at'] > utc_now_iso()
    assert INSTANCE_ID not in caplog.text and INSTANCE_ID not in str(saved)


def test_an_undecodable_payload_fails_the_row(db, caplog):
    oid = db.enqueue_outbox('vote', '{not json', community_id=CID)
    caplog.set_level('DEBUG')
    client = FakeClient()
    outbox.drain(db, client=client)
    saved = row(db, oid)
    assert saved['status'] == 'failed' and saved['last_error'] == outbox.BAD_PAYLOAD_REASON
    assert client.calls == []
    assert '{not json' not in caplog.text


def test_clear_hold_removes_both_settings(db):
    community_hold.record_hold(db, FUTURE)
    assert community_hold.active_hold(db)[0] == FUTURE
    community_hold.clear_hold(db)
    assert community_hold.active_hold(db) == (None, None)
    assert db.get_setting(community_hold.HOLD_SINCE_KEY) is None


def test_release_rate_limited_outbox_leaves_other_deferrals(db):
    limited, backoff = queue_vote(db), queue_vote(db, community_id='22222222-2222-4222-8222-222222222222')
    db.finish_outbox(limited, 'pending', error='rate_limited', next_attempt_at=FUTURE)
    db.finish_outbox(backoff, 'pending', error='unreachable', next_attempt_at=FUTURE)
    assert db.release_rate_limited_outbox() == 1
    assert row(db, limited)['next_attempt_at'] is None
    assert row(db, backoff)['next_attempt_at'] == FUTURE
    assert db.release_rate_limited_outbox() == 0


def test_a_new_429_records_the_hold_again_after_clear(db):
    queue_vote(db)
    community_hold.record_hold(db, FUTURE)
    community_hold.clear_hold(db)
    client = FakeClient(Result('rate_limited', 429, {'code': 'rate_limited'}, FUTURE, 'rate_limited'))
    assert outbox.drain(db, client=client)['deferred'] == 1
    assert community_hold.active_hold(db)[0] == FUTURE
