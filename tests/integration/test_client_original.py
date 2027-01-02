"""The original audio route of the client API, and original positions through sync and playback."""
import logging
import time

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('client_original_', secret_key='client-original-secret', passphrase='client-original-passphrase')

import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
import main_app.routes as routes_mod  # noqa: E402
from api import limiter  # noqa: E402
from main_app import app  # noqa: E402
from utils.http import redact_feed_credentials  # noqa: E402

PW = 'correct-password-123456'
SLUG = 'client-original'
EP = 'bbbbbbbbbbb1'
EP_NONE = 'bbbbbbbbbbb2'
AUDIO = b'ID3' + bytes(range(256)) * 8
ORIGINAL_TEMPLATE = '/client/feeds/{slug}/episodes/{episode_id}/original.mp3'
NOW = int(time.time() * 1000)

pytestmark = pytest.mark.usefixtures('no_feed_fetch')


def url(episode_id=EP, slug=SLUG):
    return f'/api/v1/client/feeds/{slug}/episodes/{episode_id}/original.mp3'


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
    d.create_podcast(SLUG, 'https://example.com/client-original.xml', 'Client Original')
    for ident in (EP, EP_NONE):
        d.upsert_episode(SLUG, ident, title=f'Episode {ident}', original_url=f'https://example.com/{ident}.mp3',
                         status='discovered')
    d.upsert_episode(SLUG, EP, status='processed', processed_version=1, processed_file=f'episodes/{EP}-v1.mp3',
                     original_file=f'episodes/{EP}-original.mp3', original_duration=600.0, new_duration=540.0)
    path = routes_mod.storage.get_original_path(SLUG, EP)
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


def headers(db, device_id='phone', profile_id=None):
    token = issue_device(db, profile_id or db.first_profile_id(), device_id, app_id='app.example.player')['token']
    return {'Authorization': f'Bearer {token}'}


def test_the_original_is_served_with_a_device_token(client, db):
    response = client.get(url(), headers=headers(db))
    assert response.status_code == 200 and response.data == AUDIO
    assert response.headers['Content-Type'] == 'audio/mpeg' and response.headers['Accept-Ranges'] == 'bytes'


def test_a_range_request_returns_206_with_the_right_bytes(client, db):
    response = client.get(url(), headers={**headers(db), 'Range': 'bytes=10-19'})
    assert response.status_code == 206 and response.data == AUDIO[10:20]
    assert response.headers['Content-Range'] == f'bytes 10-19/{len(AUDIO)}'


def test_no_token_is_401(client, db):
    assert client.get(url()).status_code == 401
    assert client.get(url(), headers={'Authorization': 'Bearer not-a-device-token'}).status_code == 401


def test_another_profile_reads_the_same_original(client, db):
    other = db.create_profile('second-user', 'Second')['id']
    assert client.get(url(), headers=headers(db, 'tablet', other)).data == AUDIO


def test_not_retained_is_404_with_the_contract_code(client, db):
    response = client.get(url(EP_NONE), headers=headers(db))
    assert_response_conforms('get', ORIGINAL_TEMPLATE, response, 404)
    assert response.get_json()['code'] == 'original_not_retained'


def test_a_missing_file_is_404_with_the_same_code(client, db):
    routes_mod.storage.get_original_path(SLUG, EP).unlink()
    response = client.get(url(), headers=headers(db))
    assert response.status_code == 404 and response.get_json()['code'] == 'original_not_retained'


def test_unknown_feed_and_episode_are_404_with_codes(client, db):
    bad_feed = client.get(url(slug='no-such-feed'), headers=headers(db))
    assert bad_feed.status_code == 404 and bad_feed.get_json()['code'] == 'unknown_show'
    bad_episode = client.get(url('ffffffffffff'), headers=headers(db))
    assert bad_episode.status_code == 404 and bad_episode.get_json()['code'] == 'unknown_episode'


def test_playback_original_url_is_the_route_when_retained_else_null(client, db):
    auth = headers(db)
    kept = client.get(f'/api/v1/client/feeds/{SLUG}/episodes/{EP}/playback', headers=auth).get_json()
    assert kept['playback']['originalUrl'].split('?')[0].endswith(url())
    assert kept['playback']['originalUrl'].startswith('http')
    gone = client.get(f'/api/v1/client/feeds/{SLUG}/episodes/{EP_NONE}/playback', headers=auth).get_json()
    assert gone['playback']['originalUrl'] is None


def device_key(db, device_id='phone', profile_id=None):
    return issue_device(db, profile_id or db.first_profile_id(), device_id, app_id='app.example.player')['feed_key']


def keyed(key, episode_id=EP):
    return f'{url(episode_id)}?key={key}'


def failures(db):
    return db.get_connection().execute('SELECT COUNT(*) FROM auth_failures').fetchone()[0]


def test_the_original_url_as_given_streams_with_no_header_and_seeks(client, db):
    auth = headers(db)
    link = client.get(f'/api/v1/client/feeds/{SLUG}/episodes/{EP}/playback', headers=auth).get_json()['playback']['originalUrl']
    path = link[link.index('/api/v1'):]
    assert '?key=' in path
    full = client.get(path)
    assert full.status_code == 200 and full.data == AUDIO
    part = client.get(path, headers={'Range': 'bytes=10-19'})
    assert part.status_code == 206 and part.data == AUDIO[10:20]
    assert failures(db) == 0


def test_the_original_url_carries_the_key_even_with_feed_authentication_off(client, db):
    assert db.get_setting('feed_auth_enabled') == 'false'
    auth = headers(db, 'tablet')
    link = client.get(f'/api/v1/client/feeds/{SLUG}/episodes/{EP}/playback', headers=auth).get_json()['playback']['originalUrl']
    assert '?key=' in link
    assert client.get(link[link.index('/api/v1'):]).status_code == 200


def test_the_key_of_another_profiles_device_reads_the_same_original(client, db):
    other = db.create_profile('second-user', 'Second')['id']
    assert client.get(keyed(device_key(db, 'tablet', other))).data == AUDIO


def test_wrong_revoked_global_and_subscriber_keys_are_401_and_not_counted(client, db):
    good = device_key(db)
    key_id = good.split('.')[0]
    wrong = f'{key_id}.{"0" * 64}'
    db.set_setting('feed_auth_key', 'a' * 64, is_default=False)
    subscriber = db.create_feed_subscriber_key(SLUG, 'test')
    sub_token = subscriber['token']
    revoked = device_key(db, 'old-phone')
    db.revoke_device(db.first_profile_id(), 'old-phone')
    for bad in (wrong, revoked, 'a' * 64, sub_token, 'garbage', ''):
        response = client.get(keyed(bad))
        assert response.status_code == 401 and response.get_json()['code'] == 'invalid_token', bad
    assert client.get(keyed(good)).status_code == 200
    assert failures(db) == 0


def test_no_other_client_route_takes_the_key(client, db):
    key = device_key(db)
    for path in (f'/api/v1/client/feeds/{SLUG}/episodes/{EP}/playback', '/api/v1/client/events',
                 '/api/v1/client/listening/up-next', '/api/v1/client/me'):
        assert client.get(f'{path}?key={key}').status_code == 401, path


def test_a_header_beats_the_key(client, db):
    assert client.get(keyed('garbage'), headers=headers(db, 'tablet')).status_code == 200


def test_the_key_does_not_reach_the_logs(client, db, caplog):
    key = device_key(db)
    with caplog.at_level(logging.DEBUG):
        assert client.get(keyed(key)).status_code == 200
        assert client.get(keyed(f'{key[:16]}.{"0" * 64}')).status_code == 401
    assert key not in caplog.text and key.split('.')[1] not in caplog.text
    assert redact_feed_credentials(f'GET {keyed(key)}') == f'GET {url()}?key=[redacted-feed-key]'


def test_with_no_retained_original_the_route_is_404_and_the_link_is_null_never_the_publisher(client, db):
    key = device_key(db)
    response = client.get(keyed(key, EP_NONE))
    assert response.status_code == 404 and response.get_json()['code'] == 'original_not_retained'
    assert response.headers.get('Location') is None
    playback = client.get(f'/api/v1/client/feeds/{SLUG}/episodes/{EP_NONE}/playback', headers=headers(db, 'tablet')).get_json()
    assert playback['playback']['originalUrl'] is None
    assert playback['playback']['publisherAudioUrl'] == f'https://example.com/{EP_NONE}.mp3'


def sync(client, auth, progress=(), since=0, device='phone'):
    return client.post('/api/v1/client/listening/sync', headers=auth, json={
        'deviceId': device, 'clientTime': NOW, 'since': since, 'progress': list(progress)})


def test_sync_and_playback_return_the_converted_position_and_conform(client, db):
    db.save_processing_assets(SLUG, EP, {'applied_cuts': [{'start': 100.0, 'end': 160.0, 'replacement_duration': 0.0}]})
    auth = headers(db)
    sent = sync(client, auth, [{'slug': SLUG, 'episodeId': EP, 'positionSeconds': 140.0, 'played': False,
                                'changedAt': NOW, 'originalPositionSeconds': 200.0, 'audio': 'clean'}])
    assert_response_conforms('post', '/client/listening/sync', sent)
    other = headers(db, 'tablet')
    back = sync(client, other, device='tablet')
    assert_response_conforms('post', '/client/listening/sync', back)
    entry = back.get_json()['progress'][0]
    assert entry['positionSeconds'] == 140.0 and entry['converted'] is True and entry['originalPositionSeconds'] == 200.0
    playback = client.get(f'/api/v1/client/feeds/{SLUG}/episodes/{EP}/playback', headers=other)
    assert_response_conforms('get', '/client/feeds/{slug}/episodes/{episode_id}/playback', playback)
    assert playback.get_json()['progress']['converted'] is True and playback.get_json()['progress']['approximate'] is False


def test_sync_rejects_a_bad_audio_kind(client, db):
    response = sync(client, headers(db), [{'slug': SLUG, 'episodeId': EP, 'positionSeconds': 1, 'played': False,
                                           'changedAt': NOW, 'audio': 'server_original'}])
    assert response.status_code == 400
