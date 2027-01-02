"""GET /client/events: the cursor, paging, resync, the playback object on each event and per-profile visibility."""
import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms
from utils.episode_paths import episode_relative_path

bootstrap('client_events_api_', secret_key='client-events-secret', passphrase='client-events-passphrase')

import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
from api import limiter  # noqa: E402
from main_app import app  # noqa: E402
from utils.time import now_ms  # noqa: E402

PW = 'correct-password-123456'
SLUG = 'client-events'
URL = '/api/v1/client/events'
TEMPLATE = '/client/events'
EPISODE_IDS = [f'{n:012x}' for n in range(1, 121)]

pytestmark = pytest.mark.usefixtures('no_feed_fetch')


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    for table in ('api_tokens', 'device_tokens', 'auth_failures', 'client_events', 'client_processing_requests'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    d.set_setting('feed_auth_enabled', 'false', is_default=False)
    d.set_setting('client_events_purged_id', '0')
    if d.get_podcast_row(SLUG):
        d.delete_podcast(SLUG)
    d.create_podcast(SLUG, 'https://example.com/client-events.xml', 'Client Events')
    for ident in EPISODE_IDS:
        d.upsert_episode(SLUG, ident, title=f'Episode {ident}', original_url=f'https://example.com/{ident}.mp3',
                         published_at='2026-01-01T00:00:00Z', status='discovered')
    feeds_mod.invalidate_feed_cache()
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    limiter.reset()
    d.set_setting('app_password', '')
    for table in ('api_tokens', 'device_tokens', 'auth_failures', 'client_events', 'client_processing_requests'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    d.delete_podcast(SLUG)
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


def get(client, device, since=None, **kw):
    return client.get(URL if since is None else f'{URL}?since={since}', headers=device(**kw))


def first_cursor(client, device):
    return get(client, device).get_json()['cursor']


def test_needs_a_device_token(client, db):
    assert client.get(URL).status_code == 401


def test_the_first_call_has_no_events_and_a_cursor_for_the_present(client, db, device):
    db.record_client_event('episode_ready', slug=SLUG, episode_id=EPISODE_IDS[0])
    response = get(client, device)
    assert_response_conforms('get', TEMPLATE, response)
    body = response.get_json()
    assert body['events'] == [] and body['more'] is False and body['pollAfter'] >= 1 and 'resync' not in body
    assert get(client, device, body['cursor']).get_json()['events'] == []


def test_events_after_the_cursor_carry_the_episode_with_its_playback_object(client, db, device):
    cursor = first_cursor(client, device)
    db.upsert_episode(SLUG, EPISODE_IDS[0], status='processed', processed_version=1,
                      processed_file=episode_relative_path(EPISODE_IDS[0], 1), new_duration=90.0, original_duration=100.0)
    db.record_client_event('version_changed', slug=SLUG, episode_id=EPISODE_IDS[0], previous_version=0, current_version=1)
    db.record_client_event('episode_ready', slug=SLUG, episode_id=EPISODE_IDS[1])
    response = get(client, device, cursor)
    assert_response_conforms('get', TEMPLATE, response)
    body = response.get_json()
    changed, ready = body['events']
    assert changed['type'] == 'version_changed' and (changed['previousVersion'], changed['currentVersion']) == (0, 1)
    assert changed['episode']['episodeId'] == EPISODE_IDS[0] and changed['episode']['playback']['state'] == 'ready'
    assert ready['type'] == 'episode_ready' and 'previousVersion' not in ready and ready['at'] > 0
    assert get(client, device, body['cursor']).get_json()['events'] == []


def test_a_page_holds_100_events_and_more_says_the_rest_is_waiting(client, db, device):
    cursor = first_cursor(client, device)
    for ident in EPISODE_IDS[:105]:
        db.record_client_event('episode_ready', slug=SLUG, episode_id=ident)
    first = get(client, device, cursor).get_json()
    assert len(first['events']) == 100 and first['more'] is True
    second = get(client, device, first['cursor']).get_json()
    assert [e['episode']['episodeId'] for e in first['events'] + second['events']] == EPISODE_IDS[:105]
    assert second['more'] is False
    assert get(client, device, second['cursor']).get_json()['events'] == []


def test_a_malformed_cursor_is_400(client, db, device):
    for bad in ('not-a-cursor', '', 'W10', 'WyJhIl0', 'WzEuNV0'):
        response = get(client, device, bad)
        assert response.status_code == 400, bad
        assert_response_conforms('get', TEMPLATE, response, status=400)


def test_a_cursor_older_than_the_purge_horizon_resyncs(client, db, device):
    cursor = first_cursor(client, device)
    old = db.record_client_event('episode_ready', slug=SLUG, episode_id=EPISODE_IDS[0])
    db.get_connection().execute("UPDATE client_events SET at = ? WHERE id = ?", (now_ms() - 40 * 86_400_000, old))
    db.get_connection().commit()
    current = db.record_client_event('episode_ready', slug=SLUG, episode_id=EPISODE_IDS[1])
    assert db.purge_client_events(30) == 1
    response = get(client, device, cursor)
    assert_response_conforms('get', TEMPLATE, response)
    body = response.get_json()
    assert body['resync'] is True and body['events'] == [] and body['more'] is False
    fresh = get(client, device, body['cursor']).get_json()
    assert fresh['events'] == [] and 'resync' not in fresh
    caught_up = get(client, device, _cursor(old)).get_json()
    assert [e['episode']['episodeId'] for e in caught_up['events']] == [EPISODE_IDS[1]] and current > old


def test_a_cursor_from_the_future_resyncs(client, db, device):
    assert get(client, device, _cursor(10_000)).get_json()['resync'] is True


def _cursor(event_id):
    from client_api.events import encode_cursor
    return encode_cursor(event_id)


def test_a_changed_retention_applies_to_the_next_purge_without_a_restart(client, db, device):
    cursor = first_cursor(client, device)
    db.record_client_event('episode_ready', slug=SLUG, episode_id=EPISODE_IDS[0])
    db.get_connection().execute("UPDATE client_events SET at = ?", (now_ms() - 5 * 86_400_000,))
    db.get_connection().commit()
    assert db.purge_client_events(30) == 0
    assert get(client, device, cursor).get_json().get('resync') is None
    assert db.purge_client_events(1) == 1
    assert get(client, device, cursor).get_json()['resync'] is True


def test_events_of_a_deleted_episode_are_dropped(client, db, device):
    cursor = first_cursor(client, device)
    db.record_client_event('episode_ready', slug=SLUG, episode_id=EPISODE_IDS[0])
    db.record_client_event('episode_ready', slug=SLUG, episode_id=EPISODE_IDS[1])
    db.get_connection().execute("DELETE FROM episodes WHERE episode_id = ?", (EPISODE_IDS[0],))
    db.get_connection().commit()
    events = get(client, device, cursor).get_json()['events']
    assert [e['episode']['episodeId'] for e in events] == [EPISODE_IDS[1]]


def test_a_private_event_reaches_only_its_profile(client, db, device):
    other = db.create_profile('other-person', 'Other')['id']
    cursors = {p: first_cursor(client, lambda **_: device(profile_id=p)) for p in (db.first_profile_id(), other)}
    ready = db.record_client_event('episode_ready', slug=SLUG, episode_id=EPISODE_IDS[0])
    db.record_client_event('requested_ready', slug=SLUG, episode_id=EPISODE_IDS[0], profile_id=other, covers_event_id=ready)
    db.record_client_event('awaiting_approval', slug=SLUG, episode_id=EPISODE_IDS[1])
    mine = get(client, device, cursors[db.first_profile_id()]).get_json()['events']
    theirs = get(client, device, cursors[other], profile_id=other).get_json()['events']
    assert [e['type'] for e in mine] == ['episode_ready', 'awaiting_approval']
    assert [e['type'] for e in theirs] == ['requested_ready', 'awaiting_approval']


def test_a_cursor_does_not_get_stuck_behind_events_the_profile_cannot_see(client, db, device):
    other = db.create_profile('other-person', 'Other')['id']
    cursor = first_cursor(client, device)
    db.record_client_event('requested_ready', slug=SLUG, episode_id=EPISODE_IDS[0], profile_id=other)
    body = get(client, device, cursor).get_json()
    assert body['events'] == [] and body['cursor'] != cursor
    assert get(client, device, body['cursor']).get_json()['events'] == []


def test_poll_after_follows_the_episodes_the_profile_requested(client, db, device):
    pid = db.get_podcast_row(SLUG)['id']
    assert get(client, device).get_json()['pollAfter'] == 300
    db.upsert_episode(SLUG, EPISODE_IDS[0], status='pending')
    db.get_connection().execute(
        "INSERT INTO auto_process_queue (podcast_id, episode_id, original_url, status) VALUES (?, ?, 'u', 'pending')",
        (pid, EPISODE_IDS[0]))
    db.get_connection().commit()
    db.record_client_requests(db.first_profile_id(), None, [(pid, EPISODE_IDS[0])], 'prepare')
    assert get(client, device).get_json()['pollAfter'] == 30
    other = db.create_profile('other-person', 'Other')['id']
    assert get(client, device, profile_id=other).get_json()['pollAfter'] == 300


def test_the_change_feed_shares_the_status_group_with_the_playback_answer(client, db, device):
    limiter.enabled = True
    limiter.reset()
    for _ in range(30):
        assert get(client, device).status_code == 200
    playback = f'/api/v1/client/feeds/{SLUG}/episodes/{EPISODE_IDS[0]}/playback'
    for _ in range(30):
        assert client.get(playback, headers=device()).status_code == 200
    limited = get(client, device)
    assert limited.status_code == 429 and limited.get_json()['pollAfter'] >= 1
    assert_response_conforms('get', TEMPLATE, limited, status=429)
    assert client.get(playback, headers=device('tablet')).status_code == 200


def test_the_number_of_queries_does_not_grow_with_the_page(client, db, device):
    conn = db.get_connection()
    statements = []

    def count(cursor_after):
        statements.clear()
        conn.set_trace_callback(statements.append)
        try:
            assert get(client, device, cursor_after).status_code == 200
        finally:
            conn.set_trace_callback(None)
        return len(statements)

    cursor = first_cursor(client, device)
    for ident in EPISODE_IDS[:3]:
        db.record_client_event('episode_ready', slug=SLUG, episode_id=ident)
    small = count(cursor)
    cursor = first_cursor(client, device)
    for ident in EPISODE_IDS[:100]:
        db.record_client_event('episode_ready', slug=SLUG, episode_id=ident)
    large = count(cursor)
    assert large == small
    assert large <= 16, statements


def test_a_page_with_no_events_and_no_open_request_runs_no_playback_and_polls_at_the_idle_interval(client, db, device):
    cursor = first_cursor(client, device)
    conn = db.get_connection()
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        response = get(client, device, cursor)
    finally:
        conn.set_trace_callback(None)
    body = response.get_json()
    assert body['events'] == [] and body['pollAfter'] == 300
    touched = [s for s in statements if 'FROM episodes' in s or 'auto_process_queue' in s or 'listening_progress' in s]
    assert touched == [], touched


@pytest.mark.parametrize('raw', ['NQ', 'IjEi', 'e30', 'bnVsbA', 'WzEsMl0', 'W251bGxd', 'W1wieFwiXQ'])
def test_a_cursor_that_is_not_a_list_of_one_event_id_is_400(client, db, device, raw):
    assert get(client, device, raw).status_code == 400
