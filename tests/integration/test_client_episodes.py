"""Client episode list and playback routes, the rate limit groups, and the media version header."""
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms
from utils.episode_paths import MEDIA_VERSION_HEADER, episode_relative_path

bootstrap('client_episodes_', secret_key='client-episodes-secret', passphrase='client-episodes-passphrase')

import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
import main_app.routes as routes_mod  # noqa: E402
from api import get_status_service, limiter  # noqa: E402
from main_app import app  # noqa: E402

PW = 'correct-password-123456'
SLUG = 'client-episodes'
BASE = '/api/v1/client'
LIST_TEMPLATE = '/client/feeds/{slug}/episodes'
PLAYBACK_TEMPLATE = '/client/feeds/{slug}/episodes/{episode_id}/playback'
AUDIO = b'ID3' + bytes(range(256)) * 8
# Newest first: a, b, c, d.
EPISODES = [('aaaaaaaaaaa1', '2026-04-04T00:00:00Z'), ('aaaaaaaaaaa2', '2026-03-03T00:00:00Z'),
            ('aaaaaaaaaaa3', '2026-02-02T00:00:00Z'), ('aaaaaaaaaaa4', '2026-01-01T00:00:00Z')]

pytestmark = pytest.mark.usefixtures('no_feed_fetch')


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    for table in ('api_tokens', 'device_tokens', 'auth_failures', 'listening_progress'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    d.set_setting('feed_auth_enabled', 'false', is_default=False)
    if d.get_podcast_row(SLUG):
        d.delete_podcast(SLUG)
    d.create_podcast(SLUG, 'https://example.com/client-episodes.xml', 'Client Episodes')
    for ident, published in EPISODES:
        d.upsert_episode(SLUG, ident, title=f'Episode {ident}', original_url=f'https://example.com/{ident}.mp3',
                         published_at=published, status='discovered')
    d.upsert_episode(SLUG, EPISODES[0][0], status='processed', processed_version=2,
                     processed_file=episode_relative_path(EPISODES[0][0], 2), original_duration=600.0, new_duration=540.0)
    path = routes_mod.storage.get_episode_path(SLUG, EPISODES[0][0], version=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(AUDIO)
    feeds_mod.invalidate_feed_cache()
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    limiter.reset()
    d.set_setting('app_password', '')
    for table in ('api_tokens', 'device_tokens', 'auth_failures', 'listening_progress'):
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


def list_url(slug=SLUG, query=''):
    return f'{BASE}/feeds/{slug}/episodes{query}'


def playback_url(episode_id, slug=SLUG):
    return f'{BASE}/feeds/{slug}/episodes/{episode_id}/playback'


def test_both_routes_need_a_device_token(client, db):
    assert client.get(list_url()).status_code == 401
    assert client.get(playback_url(EPISODES[0][0])).status_code == 401


def test_unknown_feed_and_episode_are_404_with_a_code(client, db, device):
    for url, code in ((list_url('no-such-feed'), 'unknown_show'), (playback_url('aaaaaaaaaaa1', 'no-such-feed'), 'unknown_show'),
                      (playback_url('ffffffffffff'), 'unknown_episode')):
        response = client.get(url, headers=device())
        assert response.status_code == 404 and response.get_json()['code'] == code


def test_the_playback_answer_conforms_and_is_ready_for_a_processed_episode(client, db, device):
    response = client.get(playback_url(EPISODES[0][0]), headers=device())
    assert_response_conforms('get', PLAYBACK_TEMPLATE, response)
    body = response.get_json()
    assert body['slug'] == SLUG and body['episodeId'] == EPISODES[0][0] and body['progress'] is None
    playback = body['playback']
    assert playback['state'] == 'ready' and playback['mediaVersion'] == 2
    assert playback['audioUrl'].endswith(f'/episodes/{SLUG}/{EPISODES[0][0]}-v2.mp3')
    assert playback['publisherAudioUrl'] == f'https://example.com/{EPISODES[0][0]}.mp3'
    assert playback['originalUrl'] is None


def test_the_list_is_latest_first_and_pages_without_gaps(client, db, device):
    first = client.get(list_url(query='?limit=3'), headers=device())
    assert_response_conforms('get', LIST_TEMPLATE, first)
    page = first.get_json()
    assert [e['episodeId'] for e in page['episodes']] == [i for i, _ in EPISODES[:3]]
    assert page['nextCursor']
    second = client.get(list_url(query=f'?limit=3&cursor={page["nextCursor"]}'), headers=device())
    assert_response_conforms('get', LIST_TEMPLATE, second)
    assert [e['episodeId'] for e in second.get_json()['episodes']] == [EPISODES[3][0]]
    assert second.get_json()['nextCursor'] is None


def test_each_row_carries_its_own_playback_object(client, db, device):
    rows = client.get(list_url(), headers=device()).get_json()['episodes']
    assert [r['playback']['state'] for r in rows] == ['ready', 'not_requested', 'not_requested', 'not_requested']
    assert all(r['showKey'] and r['playback']['pollAfter'] >= 1 for r in rows)
    single = client.get(playback_url(EPISODES[0][0]), headers=device()).get_json()
    assert rows[0] == single


@pytest.mark.parametrize('query', ['?limit=0', '?limit=201', '?limit=abc', '?cursor=not-a-cursor', '?cursor='])
def test_bad_paging_parameters_are_400(client, db, device, query):
    assert client.get(list_url(query=query), headers=device()).status_code == 400


def test_progress_is_the_profiles_own(client, db, device):
    pid = db.get_podcast_row(SLUG)['id']
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO listening_progress (profile_id, podcast_id, episode_id, position_seconds, played, "
        "processed_version, changed_at, device_id, seq, deleted) VALUES (?, ?, ?, 321.5, 0, 1, 1700000000000, 'phone', 1, 0)",
        (db.first_profile_id(), pid, EPISODES[0][0]))
    conn.commit()
    response = client.get(playback_url(EPISODES[0][0]), headers=device())
    assert_response_conforms('get', PLAYBACK_TEMPLATE, response)
    assert response.get_json()['progress'] == {
        'positionSeconds': 321.5, 'played': False, 'changedAt': 1700000000000, 'converted': False, 'approximate': False}
    second_id = db.create_profile('second-person', 'Second Person')['id']
    assert client.get(playback_url(EPISODES[0][0]), headers=device('tablet', second_id)).get_json()['progress'] is None
    rows = client.get(list_url(), headers=device('tablet', second_id)).get_json()['episodes']
    assert all(r['progress'] is None for r in rows)


def enable_limits():
    limiter.enabled = True
    limiter.reset()


def test_a_status_burst_is_limited_per_device_and_does_not_block_sync_or_the_library(client, db, device):
    enable_limits()
    environ = {'REMOTE_ADDR': '8.8.4.4'}
    url = playback_url(EPISODES[0][0])
    codes = [client.get(url, headers=device(), environ_base=environ).status_code for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429
    limited = client.get(url, headers=device(), environ_base=environ)
    body = limited.get_json()
    assert limited.status_code == 429 and body['pollAfter'] == body['retryAfterSeconds'] == int(limited.headers['Retry-After'])
    assert client.get(list_url(), headers=device(), environ_base=environ).status_code == 200
    assert client.get(f'{BASE}/listening/up-next', headers=device(), environ_base=environ).status_code == 200
    assert client.get(url, headers=device('tablet'), environ_base=environ).status_code == 200
    assert db.get_connection().execute('SELECT COUNT(*) FROM auth_failures').fetchone()[0] == 0


def test_the_429_of_a_client_route_conforms(client, db, device):
    enable_limits()
    url = playback_url(EPISODES[0][0])
    for _ in range(60):
        client.get(url, headers=device())
    assert_response_conforms('get', PLAYBACK_TEMPLATE, client.get(url, headers=device()), status=429)


def test_the_library_group_has_its_own_allowance(client, db, device):
    enable_limits()
    codes = [client.get(list_url(), headers=device()).status_code for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429
    assert client.get(playback_url(EPISODES[0][0]), headers=device()).status_code == 200


def test_sync_and_up_next_share_one_group(client, db, device):
    enable_limits()
    up_next = f'{BASE}/listening/up-next'
    codes = [client.get(up_next, headers=device()).status_code for _ in range(121)]
    assert codes[:120] == [200] * 120 and codes[120] == 429
    sync = client.post(f'{BASE}/listening/sync', headers=device(),
                       json={'deviceId': 'phone', 'clientTime': 1700000000000, 'progress': []})
    assert sync.status_code == 429


def test_a_429_outside_the_client_path_keeps_its_shape(client, db):
    enable_limits()
    codes = [client.post('/api/v1/auth/login', json={'password': 'wrong-password-123456'}).status_code for _ in range(4)]
    assert codes[-1] == 429
    body = client.post('/api/v1/auth/login', json={'password': 'wrong-password-123456'}).get_json()
    assert 'retryAfterSeconds' in body and 'pollAfter' not in body


def test_the_feed_responses_state_the_media_version(client, db):
    ident = EPISODES[0][0]
    routes_mod.storage.save_transcript_vtt(SLUG, ident, 'WEBVTT\n\n')
    routes_mod.storage.save_chapters_json(SLUG, ident, {'version': '1.2.0', 'chapters': [{'startTime': 0, 'title': 'One'}]})
    feeds_mod.invalidate_feed_cache()
    audio = client.get(f'/episodes/{SLUG}/{ident}.mp3')
    assert audio.status_code == 200 and audio.headers[MEDIA_VERSION_HEADER] == '2'
    assert client.get(f'/episodes/{SLUG}/{ident}-v1.mp3').headers[MEDIA_VERSION_HEADER] == '2'
    vtt = client.get(f'/episodes/{SLUG}/{ident}.vtt')
    chapters = client.get(f'/episodes/{SLUG}/{ident}/chapters.json')
    assert vtt.headers[MEDIA_VERSION_HEADER] == chapters.headers[MEDIA_VERSION_HEADER] == '2'
    assert MEDIA_VERSION_HEADER in vtt.headers['Access-Control-Expose-Headers']
    assert audio.headers[MEDIA_VERSION_HEADER] == vtt.headers[MEDIA_VERSION_HEADER]


def test_the_first_plain_cut_is_served_as_version_zero(client, db):
    ident = EPISODES[1][0]
    db.upsert_episode(SLUG, ident, status='processed', processed_version=0, processed_file=episode_relative_path(ident, 0))
    path = routes_mod.storage.get_episode_path(SLUG, ident, version=0)
    path.write_bytes(AUDIO)
    assert client.get(f'/episodes/{SLUG}/{ident}.mp3').headers[MEDIA_VERSION_HEADER] == '0'


def test_errors_carry_no_media_version(client, db):
    assert MEDIA_VERSION_HEADER not in client.get(f'/episodes/{SLUG}/{EPISODES[1][0]}.vtt').headers
    assert MEDIA_VERSION_HEADER not in client.get(f'/episodes/{SLUG}/{EPISODES[1][0]}/chapters.json').headers
    with patch('main_app.processing.start_background_processing', return_value=(True, 'started')):
        pending = client.get(f'/episodes/{SLUG}/{EPISODES[2][0]}.mp3')
    assert pending.status_code in (503, 404) and MEDIA_VERSION_HEADER not in pending.headers
    assert get_status_service().get_status().current_job is None


def test_the_admin_episode_list_and_detail_state_the_media_version(client, db):
    admin = app.test_client()
    assert admin.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    listed = admin.get(f'/api/v1/feeds/{SLUG}/episodes').get_json()['episodes']
    by_id = {e['episodeId']: e for e in listed}
    assert by_id[EPISODES[0][0]]['mediaVersion'] == 2 and by_id[EPISODES[1][0]]['mediaVersion'] is None
    detail = admin.get(f'/api/v1/feeds/{SLUG}/episodes/{EPISODES[0][0]}')
    assert detail.get_json()['mediaVersion'] == 2
    assert_response_conforms('get', '/feeds/{slug}/episodes/{episode_id}', detail)


def test_every_admin_episode_response_the_schema_gives_a_media_version_returns_it(client, db):
    admin = app.test_client()
    assert admin.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    expected = {ident: (2 if i == 0 else None) for i, (ident, _) in enumerate(EPISODES)}
    listing = admin.get(f'/api/v1/feeds/{SLUG}/episodes')
    assert_response_conforms('get', '/feeds/{slug}/episodes', listing)
    rows = {e['episodeId']: e for e in listing.get_json()['episodes']}
    assert set(rows) == set(expected)
    for ident, version in expected.items():
        assert 'mediaVersion' in rows[ident] and rows[ident]['mediaVersion'] == version, ident
        detail = admin.get(f'/api/v1/feeds/{SLUG}/episodes/{ident}')
        assert_response_conforms('get', '/feeds/{slug}/episodes/{episode_id}', detail)
        assert 'mediaVersion' in detail.get_json() and detail.get_json()['mediaVersion'] == version, ident
