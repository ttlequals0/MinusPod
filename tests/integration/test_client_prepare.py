"""Requesting processing: the prepare route, the daily request limit, and the counted audio starts."""
import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms
from utils.episode_paths import episode_relative_path

bootstrap('client_prepare_', secret_key='client-prepare-secret', passphrase='client-prepare-passphrase')

import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
import main_app.routes as routes_mod  # noqa: E402
from api import limiter  # noqa: E402
from client_api.playback import show_key  # noqa: E402
from database.client_requests import next_reset  # noqa: E402
from database.settings import instance_zone  # noqa: E402
from main_app import app, db as app_db  # noqa: E402
from processing_queue import set_processing_paused  # noqa: E402
from status_service import StatusService  # noqa: E402

PW = 'correct-password-123456'
SLUG = 'prepare-example'
BASE = '/api/v1/client'
PREPARE = '/client/episodes/prepare'
AUDIO = b'ID3' + bytes(range(256)) * 8
GLOBAL_KEY = 'd' * 64
IDS = [f'bbbbbbbbbb{i:02x}' for i in range(1, 9)]
READY = 'cccccccccc01'
CLEANED = ('api_tokens', 'device_tokens', 'auth_failures', 'client_processing_requests', 'auto_process_queue')

pytestmark = pytest.mark.usefixtures('no_feed_fetch')


def _clean(conn):
    for table in CLEANED:
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.execute("UPDATE profiles SET requests_reset_at = NULL")
    conn.commit()


@pytest.fixture
def db():
    database.Database._instance = app_db
    d = app_db
    conn = d.get_connection()
    _clean(conn)
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    d.set_setting('feed_auth_enabled', 'false', is_default=False)
    d.set_setting('client_requests_per_day', '50', is_default=False)
    d.set_setting('client_latest_per_request', '10', is_default=False)
    if d.get_podcast_row(SLUG):
        d.delete_podcast(SLUG)
    d.create_podcast(SLUG, 'https://example.com/prepare.xml', 'Prepare Example')
    for i, ident in enumerate(IDS):
        d.upsert_episode(SLUG, ident, title=f'Episode {ident}', original_url=f'https://example.com/{ident}.mp3',
                         published_at=f'2026-03-{10 - i:02d}T00:00:00Z', status='discovered')
    d.upsert_episode(SLUG, READY, title='Ready', original_url='https://example.com/ready.mp3',
                     published_at='2026-01-01T00:00:00Z', status='discovered')
    d.upsert_episode(SLUG, READY, status='processed', processed_version=1,
                     processed_file=episode_relative_path(READY, 1), original_duration=600.0, new_duration=540.0)
    path = routes_mod.storage.get_episode_path(SLUG, READY, version=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(AUDIO)
    feeds_mod.invalidate_feed_cache()
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    limiter.reset()
    set_processing_paused(False, d)
    d.set_setting('app_password', '')
    d.set_setting('feed_auth_enabled', 'false', is_default=False)
    d.set_setting('client_requests_per_day', '50', is_default=False)
    _clean(conn)
    d.delete_podcast(SLUG)
    StatusService().remove_feed_from_queue(SLUG)
    feeds_mod.invalidate_feed_cache()


@pytest.fixture
def client():
    return app.test_client()


@pytest.fixture
def device(db):
    issued = {}

    def headers(device_id='phone', profile_id=None):
        profile_id = profile_id or db.first_profile_id()
        if (device_id, profile_id) not in issued:
            token = issue_device(db, profile_id, device_id, app_id='app.example.player')['token']
            issued[(device_id, profile_id)] = {'Authorization': f'Bearer {token}'}
        return issued[(device_id, profile_id)]

    return headers


def key_of(db):
    return show_key(db.get_podcast_row(SLUG))


def keys(db, *idents):
    return [{'showKey': key_of(db), 'episodeId': i} for i in idents]


def prepare(client, headers, body):
    return client.post(f'{BASE}/episodes/prepare', json=body, headers=headers)


def status_of(db, ident):
    return db.get_episode(SLUG, ident)['status']


def ledger(db, **where):
    sql = 'SELECT * FROM client_processing_requests'
    if where:
        sql += ' WHERE ' + ' AND '.join(f'{c} = ?' for c in where)
    return [dict(r) for r in db.get_connection().execute(sql, list(where.values()))]  # noqa: S608


def next_midnight_ms():
    return int(next_reset(instance_zone(app_db)).timestamp() * 1000)


# --- the route ---------------------------------------------------------------

def test_the_route_needs_a_device_token(client, db):
    assert client.post(f'{BASE}/episodes/prepare', json={}).status_code == 401


def test_episodes_are_queued_counted_and_answered_with_their_playback(client, db, device):
    response = prepare(client, device(), {'episodes': keys(db, IDS[0], IDS[1])})
    assert_response_conforms('post', PREPARE, response, 202)
    body = response.get_json()
    assert body['requestsRemainingToday'] == 48
    assert [e['episodeId'] for e in body['episodes']] == IDS[:2]
    assert all(e['playback']['state'] == 'queued' for e in body['episodes'])
    assert all(e['playback']['pollAfter'] == 30 for e in body['episodes'])
    assert [status_of(db, i) for i in IDS[:2]] == ['pending', 'pending']
    rows = ledger(db)
    assert len(rows) == 2 and {r['source'] for r in rows} == {'prepare'} and {r['counted'] for r in rows} == {1}
    assert {r['profile_id'] for r in rows} == {db.first_profile_id()}
    assert db.get_connection().execute(
        "SELECT COUNT(*) FROM auto_process_queue WHERE status = 'pending'").fetchone()[0] == 2


def test_a_show_with_latest_queues_the_newest_episodes(client, db, device):
    response = prepare(client, device(), {'showKey': key_of(db), 'latest': 2})
    assert_response_conforms('post', PREPARE, response, 202)
    assert [e['episodeId'] for e in response.get_json()['episodes']] == IDS[:2]
    assert [status_of(db, i) for i in IDS[:3]] == ['pending', 'pending', 'discovered']


@pytest.mark.parametrize('body', [
    {}, {'latest': 2}, {'episodes': [], }, {'episodes': 'x'}, {'showKey': 'x', 'episodes': []},
    {'episodes': [{'showKey': 'x', 'episodeId': 'short'}]}, {'episodes': [{'showKey': 'x'}]},
    {'showKey': 'x'}, {'showKey': 'x', 'latest': 0}, {'showKey': 'x', 'latest': '2'}, {'showKey': 'x', 'latest': True},
    {'showKey': 1, 'latest': 1}, {'showKey': 'x', 'latest': 11}, [1],
])
def test_a_request_of_another_shape_is_400(client, db, device, body):
    response = prepare(client, device(), body)
    assert_response_conforms('post', PREPARE, response, 400)
    assert ledger(db) == []


def test_episodes_with_latest_is_400(client, db, device):
    assert prepare(client, device(), {'episodes': keys(db, IDS[0]), 'latest': 1}).status_code == 400


def test_more_than_fifty_episodes_is_400(client, db, device):
    many = [{'showKey': key_of(db), 'episodeId': f'{i:012x}'} for i in range(51)]
    assert prepare(client, device(), {'episodes': many}).status_code == 400


def test_latest_above_the_setting_is_400_and_the_setting_is_followed(client, db, device):
    body = {'showKey': key_of(db), 'latest': 4}
    db.set_setting('client_latest_per_request', '3', is_default=False)
    refused = prepare(client, device(), body)
    assert_response_conforms('post', PREPARE, refused, 400)
    assert '3' in refused.get_json()['error']
    db.set_setting('client_latest_per_request', '4', is_default=False)
    assert prepare(client, device(), body).status_code == 202


def test_an_unknown_show_or_episode_is_404_and_nothing_is_queued(client, db, device):
    unknown = prepare(client, device(), {'showKey': '00000000-0000-4000-8000-000000000000', 'latest': 1})
    assert_response_conforms('post', PREPARE, unknown, 404)
    assert unknown.get_json()['code'] == 'unknown_show'
    mixed = prepare(client, device(), {'episodes': [*keys(db, IDS[0]), *keys(db, 'ffffffffffff')]})
    assert_response_conforms('post', PREPARE, mixed, 404)
    assert mixed.get_json()['code'] == 'unknown_episode'
    assert status_of(db, IDS[0]) == 'discovered' and ledger(db) == []


def test_a_ready_episode_is_returned_and_not_counted(client, db, device):
    response = prepare(client, device(), {'episodes': keys(db, READY, IDS[0])})
    body = response.get_json()
    assert [e['playback']['state'] for e in body['episodes']] == ['ready', 'queued']
    assert body['requestsRemainingToday'] == 49 and len(ledger(db)) == 1


def test_an_episode_already_queued_is_not_counted_again_and_is_kept_for_the_second_profile(client, db, device):
    prepare(client, device(), {'episodes': keys(db, IDS[0])})
    again = prepare(client, device(), {'episodes': keys(db, IDS[0])}).get_json()
    assert again['requestsRemainingToday'] == 49 and len(ledger(db)) == 1
    second = db.create_profile('listener2', 'Listener 2')['id']
    other = prepare(client, device('tablet', second), {'episodes': keys(db, IDS[0])}).get_json()
    assert other['requestsRemainingToday'] == 50
    rows = ledger(db, profile_id=second)
    assert len(rows) == 1 and rows[0]['counted'] == 0
    assert other['episodes'][0]['playback']['pollAfter'] == 30
    assert db.profiles_requesting_episode(db.get_podcast_row(SLUG)['id'], IDS[0]) == [db.first_profile_id(), second]


def test_an_audio_removed_episode_counts_as_any_other(client, db, device):
    conn = db.get_connection()
    conn.execute("INSERT INTO processing_history (podcast_id, podcast_slug, podcast_title, episode_id, episode_title, "
                 "processed_at, status) VALUES (?, ?, 'Prepare Example', ?, 'Episode', '2026-01-01T00:00:00Z', 'completed')",
                 (db.get_podcast_row(SLUG)['id'], SLUG, IDS[4]))
    conn.commit()
    response = prepare(client, device(), {'episodes': keys(db, IDS[4])})
    body = response.get_json()
    assert body['episodes'][0]['playback']['state'] == 'queued'
    assert body['requestsRemainingToday'] == 49 and ledger(db)[0]['counted'] == 1


def test_the_limit_is_all_or_nothing_and_reports_the_reset(client, db, device):
    db.set_setting('client_requests_per_day', '2', is_default=False)
    refused = prepare(client, device(), {'episodes': keys(db, *IDS[:3])})
    assert_response_conforms('post', PREPARE, refused, 429)
    body = refused.get_json()
    assert body['code'] == 'daily_request_limit' and body['resetAt'] == next_midnight_ms()
    assert refused.headers['Retry-After'] == str(body['retryAfterSeconds']) == str(body['pollAfter'])
    assert 1 <= body['retryAfterSeconds'] <= 86400
    assert [status_of(db, i) for i in IDS[:3]] == ['discovered'] * 3 and ledger(db) == []
    assert prepare(client, device(), {'episodes': keys(db, *IDS[:2])}).get_json()['requestsRemainingToday'] == 0
    again = prepare(client, device(), {'episodes': keys(db, IDS[2])})
    assert again.status_code == 429 and status_of(db, IDS[2]) == 'discovered'
    assert len(ledger(db)) == 2


def test_a_request_of_only_ready_or_queued_episodes_passes_at_the_limit(client, db, device):
    db.set_setting('client_requests_per_day', '1', is_default=False)
    prepare(client, device(), {'episodes': keys(db, IDS[0])})
    again = prepare(client, device(), {'episodes': keys(db, READY, IDS[0])})
    assert again.status_code == 202 and again.get_json()['requestsRemainingToday'] == 0


def test_another_profile_can_still_request_at_the_limit(client, db, device):
    db.set_setting('client_requests_per_day', '1', is_default=False)
    assert prepare(client, device(), {'episodes': keys(db, IDS[0])}).status_code == 202
    assert prepare(client, device(), {'episodes': keys(db, IDS[1])}).status_code == 429
    second = db.create_profile('listener2', 'Listener 2')['id']
    allowed = prepare(client, device('tablet', second), {'episodes': keys(db, IDS[1])})
    assert allowed.status_code == 202 and allowed.get_json()['requestsRemainingToday'] == 0


def test_a_changed_limit_applies_at_once(client, db, device):
    db.set_setting('client_requests_per_day', '1', is_default=False)
    prepare(client, device(), {'episodes': keys(db, IDS[0])})
    assert prepare(client, device(), {'episodes': keys(db, IDS[1])}).status_code == 429
    db.set_setting('client_requests_per_day', '3', is_default=False)
    response = prepare(client, device(), {'episodes': keys(db, IDS[1])})
    assert response.status_code == 202 and response.get_json()['requestsRemainingToday'] == 1


def test_yesterdays_requests_do_not_count(client, db, device):
    db.set_setting('client_requests_per_day', '1', is_default=False)
    prepare(client, device(), {'episodes': keys(db, IDS[0])})
    db.get_connection().execute("UPDATE client_processing_requests SET day = '2000-01-01'")
    db.get_connection().commit()
    assert prepare(client, device(), {'episodes': keys(db, IDS[1])}).status_code == 202


def test_a_paused_server_still_accepts_and_queues(client, db, device):
    set_processing_paused(True, db)
    response = prepare(client, device(), {'episodes': keys(db, IDS[0])})
    assert_response_conforms('post', PREPARE, response, 202)
    playback = response.get_json()['episodes'][0]['playback']
    assert (playback['state'], playback['waitReason']) == ('waiting', 'paused')
    assert len(ledger(db)) == 1 and status_of(db, IDS[0]) == 'pending'


def test_an_episode_the_feed_filters_out_is_returned_and_not_queued(client, db, device):
    db.update_podcast(SLUG, title_skip_patterns=json.dumps(['Episode ' + IDS[0]]))
    response = prepare(client, device(), {'episodes': keys(db, IDS[0], IDS[1])})
    states = [e['playback']['state'] for e in response.get_json()['episodes']]
    assert states == ['not_requested', 'queued'] and len(ledger(db)) == 1


def test_a_failed_queueing_takes_the_ledger_rows_back(client, db, device):
    with patch('client_api.prepare.enqueue_pending_episodes', side_effect=RuntimeError('boom')):
        client.application.config['PROPAGATE_EXCEPTIONS'] = False
        response = prepare(client, device(), {'episodes': keys(db, IDS[0])})
    assert response.status_code == 500 and ledger(db) == []


def test_the_rate_limit_group_is_the_status_group(client, db, device):
    limiter.enabled = True
    headers = device()
    body = {'episodes': keys(db, READY)}
    codes = [prepare(client, headers, body).status_code for _ in range(61)]
    assert codes[:60] == [202] * 60 and codes[60] == 429


# --- the audio route ---------------------------------------------------------

def _enable_keys(db):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', GLOBAL_KEY, is_default=False)


def _audio(client, key, ident=IDS[0], method='get'):
    return getattr(client, method)(f'/episodes/{SLUG}/{ident}.mp3?key={key}')


def _start_marks_processing(*args, **kwargs):
    app_db.upsert_episode(SLUG, args[1], status='processing')
    return True, 'started'


def test_a_device_key_start_is_counted_once(client, db):
    _enable_keys(db)
    device = issue_device(db, db.first_profile_id(), 'phone')
    with patch('main_app.processing.start_background_processing', side_effect=_start_marks_processing) as start:
        first = _audio(client, device['feed_key'])
        repeat = [_audio(client, device['feed_key']) for _ in range(3)]
    assert first.status_code == 503 and all(r.status_code == 503 for r in repeat)
    assert start.call_count == 1
    rows = ledger(db)
    assert len(rows) == 1 and rows[0]['source'] == 'audio' and rows[0]['counted'] == 1
    assert rows[0]['device_id'] == device['id'] and db.requests_used_today(db.first_profile_id()) == 1


def test_a_busy_queue_enqueue_is_counted_once_and_repeats_are_not(client, db):
    _enable_keys(db)
    device = issue_device(db, db.first_profile_id(), 'phone')
    with patch('main_app.processing.start_background_processing', return_value=(False, 'queue_busy:x:y')):
        responses = [_audio(client, device['feed_key']) for _ in range(3)]
    assert [r.status_code for r in responses] == [503] * 3
    assert len(ledger(db, counted=1)) == 1


def test_at_the_limit_a_device_key_gets_429_and_nothing_starts(client, db):
    _enable_keys(db)
    db.set_setting('client_requests_per_day', '1', is_default=False)
    device = issue_device(db, db.first_profile_id(), 'phone')
    with patch('main_app.processing.start_background_processing', side_effect=_start_marks_processing) as start:
        assert _audio(client, device['feed_key'], IDS[0]).status_code == 503
        refused = _audio(client, device['feed_key'], IDS[1])
    assert refused.status_code == 429 and start.call_count == 1
    body = refused.get_json()
    assert body['code'] == 'daily_request_limit' and body['resetAt'] == next_midnight_ms()
    assert int(refused.headers['Retry-After']) == body['retryAfterSeconds']
    assert math.isclose(body['retryAfterSeconds'], next_midnight_ms() / 1000 - time.time(), abs_tol=5)
    assert len(ledger(db)) == 1 and status_of(db, IDS[1]) == 'discovered'


def test_an_episode_already_queued_is_served_at_the_limit(client, db):
    _enable_keys(db)
    db.set_setting('client_requests_per_day', '1', is_default=False)
    device = issue_device(db, db.first_profile_id(), 'phone')
    with patch('main_app.processing.start_background_processing', return_value=(False, 'queue_busy:x:y')):
        _audio(client, device['feed_key'], IDS[0])
        assert _audio(client, device['feed_key'], IDS[1]).status_code == 429
        assert _audio(client, device['feed_key'], IDS[0]).status_code == 503


def test_other_keys_and_no_key_are_never_counted_or_limited(client, db):
    db.set_setting('client_requests_per_day', '1', is_default=False)
    _enable_keys(db)
    subscriber = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
    device = issue_device(db, db.first_profile_id(), 'phone')
    db.record_client_requests(db.first_profile_id(), None, [(db.get_podcast_row(SLUG)['id'], IDS[7])], 'prepare')
    with patch('main_app.processing.start_background_processing', return_value=(False, 'queue_busy:x:y')) as start:
        assert _audio(client, GLOBAL_KEY, IDS[0]).status_code == 503
        assert _audio(client, subscriber, IDS[1]).status_code == 503
        assert _audio(client, device['feed_key'], IDS[2]).status_code == 429
        db.set_setting('feed_auth_enabled', 'false', is_default=False)
        assert client.get(f'/episodes/{SLUG}/{IDS[3]}.mp3').status_code in (200, 503)
    assert len(ledger(db)) == 1
    assert start.call_count <= 3


def test_head_and_a_published_cache_hit_are_never_counted_or_limited(client, db):
    _enable_keys(db)
    db.set_setting('client_requests_per_day', '1', is_default=False)
    device = issue_device(db, db.first_profile_id(), 'phone')
    db.record_client_requests(db.first_profile_id(), None, [(db.get_podcast_row(SLUG)['id'], IDS[7])], 'prepare')
    with patch('main_app.processing.start_background_processing') as start, \
            patch('main_app.routes._head_upstream', return_value=routes_mod.Response('', status=200)):
        head = _audio(client, device['feed_key'], IDS[0], 'head')
        cached = _audio(client, device['feed_key'], READY)
    assert head.status_code != 429 and cached.status_code == 200 and cached.get_data() == AUDIO
    assert not start.called and len(ledger(db)) == 1


def test_a_valid_device_key_is_attributed_with_feed_authentication_off(client, db):
    db.set_setting('allow_public_processing', 'true', is_default=False)
    device = issue_device(db, db.first_profile_id(), 'phone')
    with patch('main_app.processing.start_background_processing', return_value=(True, 'started')):
        _audio(client, device['feed_key'])
    assert len(ledger(db)) == 1


def test_the_reset_is_the_next_local_midnight_of_the_schedule_zone(client, db, device):
    db.set_setting('notification_timezone', 'Asia/Tokyo', is_default=False)
    try:
        db.set_setting('client_requests_per_day', '1', is_default=False)
        prepare(client, device(), {'episodes': keys(db, IDS[0])})
        refused = prepare(client, device(), {'episodes': keys(db, IDS[1])}).get_json()
        assert refused['resetAt'] == next_midnight_ms()
        assert (refused['resetAt'] // 1000) % 86400 == 15 * 3600
        assert ledger(db)[0]['day'] == db.get_connection().execute(
            "SELECT day FROM client_processing_requests").fetchone()[0]
    finally:
        db.set_setting('notification_timezone', 'UTC', is_default=False)


# --- the audio route reserves its request before it starts anything --------------

def test_concurrent_first_time_starts_with_one_request_left_start_exactly_one(client, db):
    _enable_keys(db)
    db.set_setting('client_requests_per_day', '1', is_default=False)
    device = issue_device(db, db.first_profile_id(), 'phone')
    gate = threading.Barrier(4)

    def slow_start(*args, **kwargs):
        time.sleep(0.3)
        return _start_marks_processing(*args, **kwargs)

    def request_audio(ident):
        gate.wait()
        return _audio(app.test_client(), device['feed_key'], ident).status_code

    with patch('main_app.processing.start_background_processing', side_effect=slow_start) as start:
        with ThreadPoolExecutor(4) as pool:
            codes = list(pool.map(request_audio, IDS[:4]))
    assert sorted(codes) == [429, 429, 429, 503] and start.call_count == 1
    assert len(ledger(db, counted=1)) == 1


def test_a_ledger_write_failure_starts_nothing(client, db):
    _enable_keys(db)
    device = issue_device(db, db.first_profile_id(), 'phone')
    with patch('main_app.processing.start_background_processing', side_effect=_start_marks_processing) as start, \
            patch.object(type(db), 'record_client_requests', side_effect=RuntimeError('disk full')):
        response = _audio(client, device['feed_key'])
    assert response.status_code == 503 and not start.called
    assert status_of(db, IDS[0]) == 'discovered' and ledger(db) == []


def test_a_start_that_does_not_happen_gives_the_reservation_back(client, db):
    _enable_keys(db)
    device = issue_device(db, db.first_profile_id(), 'phone')
    with patch('main_app.processing.start_background_processing', return_value=(False, 'already_processing')):
        assert _audio(client, device['feed_key']).status_code == 503
    assert ledger(db, counted=1) == [] and db.requests_used_today(db.first_profile_id()) == 0
    with patch('main_app.processing.start_background_processing', side_effect=RuntimeError('boom')):
        client.application.config['PROPAGATE_EXCEPTIONS'] = False
        assert _audio(client, device['feed_key']).status_code == 500
    assert db.requests_used_today(db.first_profile_id()) == 0


def test_an_own_audio_feed_at_the_limit_serves_the_original_and_counts_nothing(client, db):
    _enable_keys(db)
    db.set_setting('client_requests_per_day', '1', is_default=False)
    db.create_podcast('own-audio', 'local://own-audio', 'Own Audio', feed_type='local')
    db.upsert_episode('own-audio', IDS[0], title='Own', status='discovered', original_url=f'https://example.com/{IDS[0]}.mp3')
    original = routes_mod.storage.get_original_path('own-audio', IDS[0])
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(AUDIO)
    db.upsert_episode('own-audio', IDS[0], original_file=f'episodes/{IDS[0]}-original.mp3')
    device = issue_device(db, db.first_profile_id(), 'phone')
    db.record_client_requests(db.first_profile_id(), None, [(db.get_podcast_row(SLUG)['id'], IDS[7])], 'prepare')
    try:
        with patch('main_app.processing.start_background_processing') as start:
            response = client.get(f'/episodes/own-audio/{IDS[0]}.mp3?key={device["feed_key"]}')
        assert response.status_code == 200 and response.get_data() == AUDIO
        assert not start.called and len(ledger(db)) == 1
    finally:
        db.delete_podcast('own-audio')


# --- prepare follows the audio route's retry gate ----------------------------------

def _mark(db, ident, status, retry_count, age_seconds=0, **extra):
    """Put an episode in a failed-like state whose last change is age_seconds old."""
    db.get_connection().execute(
        "UPDATE episodes SET status = ?, retry_count = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?) "
        "WHERE podcast_id = ? AND episode_id = ?",
        (status, retry_count, f'-{age_seconds} seconds', db.get_podcast_row(SLUG)['id'], ident))
    for column, value in extra.items():
        db.get_connection().execute(
            f"UPDATE episodes SET {column} = ? WHERE podcast_id = ? AND episode_id = ?",  # noqa: S608
            (value, db.get_podcast_row(SLUG)['id'], ident))
    db.get_connection().commit()


@pytest.mark.parametrize('status,retries', [('failed', 1), ('failed', 4), ('streamed', 1), ('streamed', 4)])
def test_prepare_does_not_queue_an_episode_the_audio_route_would_refuse(client, db, device, status, retries):
    _mark(db, IDS[0], status, retries)
    response = prepare(client, device(), {'episodes': keys(db, IDS[0])})
    assert response.status_code == 202
    assert status_of(db, IDS[0]) == status and ledger(db) == []
    assert db.get_episode(SLUG, IDS[0])['retry_count'] == retries


@pytest.mark.parametrize('status', ['failed', 'streamed'])
def test_prepare_queues_a_retry_after_its_cooldown_and_keeps_the_retry_count(client, db, device, status):
    _mark(db, IDS[0], status, 3, age_seconds=3600, rate_limited_since='2026-01-01T00:00:00Z')
    first = prepare(client, device(), {'episodes': keys(db, IDS[0])})
    assert first.status_code == 202 and status_of(db, IDS[0]) == 'pending' and len(ledger(db, counted=1)) == 1
    stored = db.get_episode(SLUG, IDS[0])
    assert stored['retry_count'] == 3 and stored['rate_limited_since'] == '2026-01-01T00:00:00Z'
    for _ in range(3):
        prepare(client, device(), {'episodes': keys(db, IDS[0])})
    assert db.get_episode(SLUG, IDS[0])['retry_count'] == 3 and len(ledger(db, counted=1)) == 1


def test_a_discovered_episode_still_starts_fresh(client, db, device):
    _mark(db, IDS[0], 'discovered', 0, rate_limited_since='2026-01-01T00:00:00Z')
    prepare(client, device(), {'episodes': keys(db, IDS[0])})
    assert db.get_episode(SLUG, IDS[0])['rate_limited_since'] is None
