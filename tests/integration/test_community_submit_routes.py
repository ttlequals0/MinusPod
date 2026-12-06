"""POST /community-patterns/submit and GET /community-patterns/outbox: queueing, the drain and the stored results."""
import json

import pytest

import community_consent
import community_contract
import community_hold
import community_outbox
import secrets_crypto
from api import get_database
from community_client import Result
from tests.integration.fingerprint_helpers import csrf
from tests.integration.openapi_conformance import assert_response_conforms
from tests.unit.community_submit_support import (
    EDITED, OTHER, PARENT_ID, TEXT, adsieve_row, edit_row, own_row,
)
from tests.unit.test_community_outbox import FakeClient

SUBMIT = '/api/v1/community-patterns/submit'
OUTBOX = '/api/v1/community-patterns/outbox'
INSTANCE_ID = 'cd' * 32
NEW_ID = '2f6d0b81-c4a3-4e97-95b8-7a1e3d60c2f4'


@pytest.fixture
def db(app_client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-submit-routes')
    secrets_crypto.reset_cache()
    database = get_database()
    ticks = []
    monkeypatch.setattr(community_outbox, 'outbox_tick', lambda db_, *a, **k: ticks.append(1))
    database.ticks = ticks

    def reset():
        database.discard_pending_outbox()
        database.get_connection().execute('DELETE FROM community_outbox')
        database.get_connection().commit()
        database.delete_all_community_patterns()
        for key in ('community_consent', 'community_server_hold_until', 'community_server_hold_since'):
            database.clear_setting(key)
        database.clear_secret('community_instance_id')

    reset()
    yield database
    reset()
    secrets_crypto.reset_cache()


@pytest.fixture
def contributing(db):
    community_consent.store_instance_id(db, INSTANCE_ID)
    db.set_setting('community_consent', 'contribute', is_default=False)
    return db


@pytest.fixture
def own(contributing):
    pid = own_row(contributing)
    yield pid
    contributing.delete_ad_pattern(pid)


def submit(client, *items):
    return client.post(SUBMIT, json={'items': list(items)}, headers=csrf(client))


def item(pid, tier='all', **extra):
    return {'id': pid, 'tier': tier, **extra}


def test_receive_mode_409(app_client, db):
    db.set_setting('community_consent', 'receive', is_default=False)
    response = submit(app_client, item(1))
    assert response.status_code == 409 and response.get_json()['code'] == 'consent_required'
    assert db.list_outbox() == []


@pytest.mark.parametrize('items', [None, [], 'x', [1], [{'id': True, 'tier': 'all'}], [{'id': 1}],
                                   [{'id': 1, 'tier': 'all', 'overrides': 'x'}], [item(i) for i in range(1, 52)]])
def test_bad_items_400(app_client, contributing, items):
    response = app_client.post(SUBMIT, json={'items': items}, headers=csrf(app_client))
    assert response.status_code == 400


def test_submit_queues_and_drain_records_created_id(app_client, own, contributing):
    response = submit(app_client, item(own))
    assert response.status_code == 202
    assert_response_conforms('post', '/community-patterns/submit', response, 202)
    queued = response.get_json()['items'][0]
    assert queued['outcome'] == 'queued' and queued['outboxId'] and contributing.ticks
    client = FakeClient(Result('created', 201, {'result': 'created', 'community_id': NEW_ID, 'dropped_variants': []}))
    summary = community_outbox.drain(contributing, client=client)
    assert summary['sent'] == 1
    row = contributing.get_ad_pattern_by_id(own)
    assert (row['community_id'], row['community_submit_result']) == (NEW_ID, 'created') and row['community_submitted_at']
    listed = app_client.get(f"{OUTBOX}?ids={queued['outboxId']}")
    assert_response_conforms('get', '/community-patterns/outbox', listed)
    assert listed.get_json()['items'][0]['status'] == 'done'
    assert listed.get_json()['items'][0]['result']['result'] == 'created'


def test_the_queued_body_carries_no_local_identifier(app_client, own, contributing):
    submit(app_client, item(own))
    body = json.loads(contributing.list_outbox()[0]['body'])
    assert 'id' not in body and 'podcast_id' not in body and 'sponsor_match' not in body
    assert body['tier'] == 'all' and body['sponsor'] == 'Acme'
    assert contributing.list_outbox()[0]['pattern_id'] == own


def test_tier_not_allowed_refused(app_client, own, contributing):
    outcome = submit(app_client, item(own, 'show')).get_json()['items'][0]
    assert outcome['outcome'] == 'refused' and outcome['reasons'] and contributing.list_outbox() == []


def test_not_ready_pattern_refused_and_nothing_queued(app_client, contributing):
    pid = own_row(contributing, text='Too short for Acme.')
    try:
        outcome = submit(app_client, item(pid)).get_json()['items'][0]
    finally:
        contributing.delete_ad_pattern(pid)
    assert outcome['outcome'] == 'refused' and contributing.list_outbox() == []


def test_duplicate_band_sends_upvote_instead(app_client, own, contributing):
    adsieve_row(contributing, text=TEXT + ' ')
    outcome = submit(app_client, item(own)).get_json()['items'][0]
    assert outcome['outcome'] == 'confirmed_existing' and outcome['outboxId'] is None
    queued = contributing.list_outbox()
    assert [(r['kind'], r['community_id']) for r in queued] == [('vote', PARENT_ID)]
    row = contributing.get_ad_pattern_by_id(own)
    assert row['community_submit_result'] == 'confirmed_existing' and row['community_id'] is None


def test_variant_band_carries_the_link(app_client, own, contributing):
    contributing.update_ad_pattern(own, text_template=EDITED)
    adsieve_row(contributing)
    submit(app_client, item(own))
    assert json.loads(contributing.list_outbox()[0]['body'])['variant_of'] == PARENT_ID


def test_server_duplicate_keeps_own_row_without_community_id(app_client, own, contributing):
    submit(app_client, item(own))
    client = FakeClient(Result('duplicate', 200, {'result': 'duplicate', 'community_id': NEW_ID}))
    community_outbox.drain(contributing, client=client)
    row = contributing.get_ad_pattern_by_id(own)
    assert row['community_id'] is None and row['community_submit_result'] == 'duplicate'


def test_rejection_is_stored_and_visible(app_client, own, contributing):
    queued = submit(app_client, item(own)).get_json()['items'][0]
    reasons = [{'code': 'text_length', 'message': 'too short'}]
    community_outbox.drain(contributing, client=FakeClient(Result('rejected', 422, {'reasons': reasons}, None, 'rejected')))
    assert contributing.get_ad_pattern_by_id(own)['community_submit_result'] == 'rejected'
    stored = app_client.get(f"{OUTBOX}?ids={queued['outboxId']}").get_json()['items'][0]
    assert stored['status'] == 'failed' and stored['result']['reasons'] == reasons
    assert community_outbox.drain(contributing, client=FakeClient()) == {'sent': 0, 'failed': 0, 'deferred': 0}
    again = submit(app_client, item(own)).get_json()['items'][0]
    assert again['outcome'] == 'queued'


def test_rate_limited_submission_waits_and_sets_the_hold(app_client, own, contributing):
    queued = submit(app_client, item(own)).get_json()['items'][0]
    community_outbox.drain(contributing, client=FakeClient(
        Result('rate_limited', 429, {'code': 'rate_limited'}, '2099-01-01T00:00:00Z', 'rate_limited')))
    stored = app_client.get(f"{OUTBOX}?ids={queued['outboxId']}").get_json()['items'][0]
    assert stored['status'] == 'pending' and contributing.get_setting('community_server_hold_until')
    assert contributing.get_ad_pattern_by_id(own)['community_submit_result'] is None


def test_submitted_pattern_is_refused_the_second_time(app_client, own, contributing):
    submit(app_client, item(own))
    community_outbox.drain(contributing, client=FakeClient(Result('created', 201, {'result': 'created', 'community_id': NEW_ID})))
    outcome = submit(app_client, item(own)).get_json()['items'][0]
    assert outcome['outcome'] == 'refused'


def _submit_rows(db):
    return [r for r in db.list_outbox() if r['kind'] == 'submit']


def test_a_double_submit_queues_one_row(app_client, own, contributing):
    first = submit(app_client, item(own)).get_json()['items'][0]
    second = submit(app_client, item(own)).get_json()['items'][0]
    assert len(_submit_rows(contributing)) == 1 and second['outboxId'] != first['outboxId']


def test_a_submit_while_the_first_is_sending_queues_nothing_more(app_client, own, contributing):
    first = submit(app_client, item(own)).get_json()['items'][0]
    contributing.claim_due_outbox('2999-01-01T00:00:00Z', 1)
    second = submit(app_client, item(own)).get_json()['items'][0]
    assert second['outboxId'] == first['outboxId'] and len(_submit_rows(contributing)) == 1


def test_a_version_pause_queues_the_submission_and_sends_nothing(app_client, own, contributing):
    community_contract.store_contract(contributing, '9.0.0', community_consent.server_url(contributing))
    assert community_contract.writes_paused(contributing)
    queued = submit(app_client, item(own)).get_json()['items'][0]
    client = FakeClient()
    community_outbox.drain(contributing, client=client)
    assert queued['outcome'] == 'queued' and [c for c in client.calls if c[0] == 'submit'] == []
    assert _submit_rows(contributing)[0]['status'] == 'pending'


def test_a_rate_limit_hold_queues_the_submission_and_sends_nothing(app_client, own, contributing):
    community_hold.record_hold(contributing, '2099-01-01T00:00:00Z')
    queued = submit(app_client, item(own)).get_json()['items'][0]
    client = FakeClient()
    community_outbox.drain(contributing, client=client)
    assert queued['outcome'] == 'queued' and client.calls == []


def test_presend_sync_runs_once_per_drain(app_client, contributing):
    pids = [own_row(contributing), own_row(contributing, text=OTHER)]
    try:
        submit(app_client, item(pids[0]), item(pids[1]))
        client = FakeClient(Result('created', 201, {'result': 'created', 'community_id': NEW_ID}),
                            Result('created', 201, {'result': 'created', 'community_id': PARENT_ID}))
        community_outbox.drain(contributing, client=client)
    finally:
        for pid in pids:
            contributing.delete_ad_pattern(pid)
    kinds = [c[0] for c in client.calls]
    assert kinds.count('changes') == 1 and kinds.count('submit') == 2 and kinds[0] == 'changes'


def test_recheck_after_sync_turns_a_new_duplicate_into_an_upvote(app_client, own, contributing):
    submit(app_client, item(own))
    adsieve_row(contributing)
    client = FakeClient(Result('ok', 200, {'community_id': PARENT_ID, 'vote': 'up'}))
    community_outbox.drain(contributing, client=client)
    sent = [c for c in client.calls if c[0] in ('vote', 'submit')]
    assert [c[0] for c in sent] == ['vote'] and sent[0][3] == PARENT_ID
    stored = contributing.list_outbox()[0]
    assert json.loads(stored['result'])['rechecked'] == 'duplicate'
    assert contributing.get_ad_pattern_by_id(own)['community_submit_result'] == 'confirmed_existing'


def test_edited_row_submits_with_variant_of_parent(app_client, contributing):
    pid = adsieve_row(contributing)
    edit_row(contributing, pid)
    outcome = submit(app_client, item(pid)).get_json()['items'][0]
    assert outcome['outcome'] == 'queued'
    assert json.loads(contributing.list_outbox()[0]['body'])['variant_of'] == PARENT_ID
    contributing.delete_ad_pattern(pid)


def test_variant_id_stored_in_community_variant_id_not_community_id(app_client, contributing):
    pid = adsieve_row(contributing)
    edit_row(contributing, pid)
    submit(app_client, item(pid))
    community_outbox.drain(contributing, client=FakeClient(
        Result('variant', 201, {'result': 'variant', 'community_id': NEW_ID, 'variant_of': PARENT_ID})))
    row = contributing.get_ad_pattern_by_id(pid)
    assert row['community_id'] == PARENT_ID and row['community_variant_id'] == NEW_ID
    assert (row['community_submit_result'], bool(row['community_submitted_at'])) == ('variant', True)
    contributing.delete_ad_pattern(pid)


def test_variant_link_rejection_reported(app_client, contributing):
    pid = adsieve_row(contributing)
    edit_row(contributing, pid)
    queued = submit(app_client, item(pid)).get_json()['items'][0]
    reasons = [{'code': 'variant_link', 'message': 'the original is no longer active'}]
    community_outbox.drain(contributing, client=FakeClient(Result('rejected', 422, {'reasons': reasons}, None, 'rejected')))
    stored = app_client.get(f"{OUTBOX}?ids={queued['outboxId']}").get_json()['items'][0]
    assert stored['status'] == 'failed' and stored['result']['reasons'] == reasons
    assert contributing.get_ad_pattern_by_id(pid)['community_variant_id'] is None
    contributing.delete_ad_pattern(pid)


def test_unedited_adsieve_row_refused(app_client, contributing):
    pid = adsieve_row(contributing)
    outcome = submit(app_client, item(pid)).get_json()['items'][0]
    contributing.delete_ad_pattern(pid)
    assert outcome['outcome'] == 'refused' and 'Unchanged AdSieve pattern' in outcome['reasons'][0]


def test_the_instance_id_never_appears_in_a_response(app_client, own, contributing):
    submit(app_client, item(own))
    community_outbox.drain(contributing, client=FakeClient(Result('created', 201, {'result': 'created', 'community_id': NEW_ID})))
    for text in (submit(app_client, item(own)).get_data(as_text=True), app_client.get(OUTBOX).get_data(as_text=True)):
        assert INSTANCE_ID not in text


@pytest.mark.parametrize('ids', ['x', '1,x', ',', ','.join(str(i) for i in range(51))])
def test_outbox_ids_validated(app_client, db, ids):
    assert app_client.get(f'{OUTBOX}?ids={ids}').status_code == 400


RETRY = '/api/v1/community-patterns/hold/retry'
FUTURE = '2099-01-01T00:00:00Z'


def test_hold_retry_without_a_hold_changes_nothing(app_client, contributing):
    response = app_client.post(RETRY, headers=csrf(app_client))
    assert response.status_code == 200 and response.get_json() == {'cleared': False, 'released': 0}
    assert_response_conforms('post', '/community-patterns/hold/retry', response, 200)
    assert not contributing.ticks


def test_hold_retry_clears_the_hold_and_releases_deferred_rows(app_client, contributing):
    limited = contributing.enqueue_outbox('vote', json.dumps({'vote': 'up'}), community_id=NEW_ID)
    contributing.finish_outbox(limited, 'pending', error='rate_limited', next_attempt_at=FUTURE)
    community_hold.record_hold(contributing, FUTURE)
    response = app_client.post(RETRY, headers=csrf(app_client))
    assert response.status_code == 200 and response.get_json() == {'cleared': True, 'released': 1}
    assert_response_conforms('post', '/community-patterns/hold/retry', response, 200)
    assert community_hold.active_hold(contributing) == (None, None)
    assert contributing.list_outbox(ids=[limited])[0]['next_attempt_at'] is None
    assert contributing.ticks


def test_hold_retry_comes_back_when_the_server_still_limits(app_client, contributing):
    contributing.enqueue_outbox('vote', json.dumps({'vote': 'up'}), community_id=NEW_ID)
    community_hold.record_hold(contributing, FUTURE)
    app_client.post(RETRY, headers=csrf(app_client))
    client = FakeClient(Result('rate_limited', 429, {'code': 'rate_limited'}, FUTURE, 'rate_limited'))
    assert community_outbox.drain(contributing, client=client)['deferred'] == 1
    assert community_hold.active_hold(contributing)[0] == FUTURE


def test_hold_retry_needs_contribute_consent(app_client, db):
    db.set_setting('community_consent', 'receive', is_default=False)
    community_hold.record_hold(db, FUTURE)
    response = app_client.post(RETRY, headers=csrf(app_client))
    assert response.status_code == 409 and response.get_json()['code'] == 'consent_required'
    assert community_hold.active_hold(db)[0] == FUTURE


# Send during a rate limit hold

def _hold_in_the_past(db):
    db.set_setting(community_hold.HOLD_UNTIL_KEY, '2000-01-01T00:00:00Z', is_default=False)


def test_a_send_during_a_hold_is_held_in_the_outbox_and_reported_as_held(app_client, own, contributing):
    community_hold.record_hold(contributing, FUTURE)
    body = submit(app_client, item(own)).get_json()
    assert body['held'] == {'count': 1, 'until': FUTURE}
    assert body['items'][0]['outcome'] == 'queued'
    assert_response_conforms('post', '/community-patterns/submit', submit(app_client, item(own)), 202)
    row, = _submit_rows(contributing)
    assert (row['status'], row['last_error'], row['next_attempt_at']) == ('pending', 'rate_limited', FUTURE)


def test_a_send_without_a_hold_reports_no_held_block_and_a_plain_row(app_client, own, contributing):
    body = submit(app_client, item(own)).get_json()
    assert body['held'] is None
    row, = _submit_rows(contributing)
    assert (row['last_error'], row['next_attempt_at']) == (None, None)


def test_pressing_send_twice_during_a_hold_keeps_one_row(app_client, own, contributing):
    community_hold.record_hold(contributing, FUTURE)
    submit(app_client, item(own))
    second = submit(app_client, item(own)).get_json()
    assert len(_submit_rows(contributing)) == 1 and second['held']['count'] == 1


def test_guards_still_apply_during_a_hold(app_client, db, contributing):
    community_hold.record_hold(contributing, FUTURE)
    refused = submit(app_client, item(987654)).get_json()
    assert refused['items'][0]['outcome'] == 'refused' and refused['held'] == {'count': 0, 'until': FUTURE}
    assert contributing.list_outbox() == []
    db.set_setting('community_consent', 'receive', is_default=False)
    response = submit(app_client, item(1))
    assert response.status_code == 409 and response.get_json()['code'] == 'consent_required'


def test_nothing_is_sent_during_the_hold_and_the_queue_drains_in_order_when_it_ends(app_client, contributing):
    first, second = own_row(contributing), own_row(contributing, text=OTHER)
    try:
        community_hold.record_hold(contributing, FUTURE)
        submit(app_client, item(first), item(second))
        client = FakeClient()
        community_outbox.drain(contributing, client=client)
        assert [c for c in client.calls if c[0] == 'submit'] == []
        _hold_in_the_past(contributing)
        contributing.get_connection().execute(
            "UPDATE community_outbox SET next_attempt_at = '2000-01-01T00:00:00Z'")
        contributing.get_connection().commit()
        client = FakeClient(Result('created', 201, {'result': 'created', 'community_id': NEW_ID}),
                            Result('created', 201, {'result': 'created', 'community_id': NEW_ID}))
        assert community_outbox.drain(contributing, client=client)['sent'] == 2
        sent = [c[4]['text_template'] for c in client.calls if c[0] == 'submit']
        assert sent == [contributing.get_ad_pattern_by_id(first)['text_template'],
                        contributing.get_ad_pattern_by_id(second)['text_template']]
    finally:
        contributing.delete_ad_pattern(first)
        contributing.delete_ad_pattern(second)


def test_retry_now_releases_what_was_queued_during_the_hold(app_client, own, contributing):
    community_hold.record_hold(contributing, FUTURE)
    submit(app_client, item(own))
    response = app_client.post(RETRY, headers=csrf(app_client))
    assert response.get_json() == {'cleared': True, 'released': 1}
    row, = _submit_rows(contributing)
    assert row['next_attempt_at'] is None and contributing.ticks


def test_a_server_limit_after_the_hold_defers_the_rest_through_the_existing_hold(app_client, contributing):
    first, second = own_row(contributing), own_row(contributing, text=OTHER)
    try:
        community_hold.record_hold(contributing, FUTURE)
        submit(app_client, item(first), item(second))
        app_client.post(RETRY, headers=csrf(app_client))
        client = FakeClient(Result('created', 201, {'result': 'created', 'community_id': NEW_ID}),
                            Result('rate_limited', 429, {'code': 'rate_limited'}, FUTURE, 'rate_limited'))
        summary = community_outbox.drain(contributing, client=client)
        assert (summary['sent'], summary['deferred']) == (1, 1)
        assert community_hold.active_hold(contributing)[0] == FUTURE
        waiting, = [r for r in _submit_rows(contributing) if r['status'] == 'pending']
        assert (waiting['last_error'], waiting['next_attempt_at']) == ('rate_limited', FUTURE)
    finally:
        contributing.delete_ad_pattern(first)
        contributing.delete_ad_pattern(second)


def test_a_vote_during_a_hold_is_held_like_a_submission(app_client, contributing):
    from tests.unit.community_submit_support import adsieve_row
    pid = adsieve_row(contributing)
    try:
        community_hold.record_hold(contributing, FUTURE)
        from community_votes import cast_vote
        cast_vote(contributing, pid, 'up')
        row, = [r for r in contributing.list_outbox() if r['kind'] == 'vote']
        assert (row['status'], row['last_error'], row['next_attempt_at']) == ('pending', 'rate_limited', FUTURE)
    finally:
        contributing.delete_ad_pattern(pid)
