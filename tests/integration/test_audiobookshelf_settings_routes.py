"""Audiobookshelf sync settings routes and the per-feed opt-out."""
import pytest

import audiobookshelf_client
import audiobookshelf_sync
import secrets_crypto
from api import get_database
from tests.integration.fingerprint_helpers import csrf
from tests.sync_helpers import reset_sync_settings
from tests.integration.openapi_conformance import assert_response_conforms
from utils.sync_http import Result

URL = '/api/v1/settings/audiobookshelf'
FULL = {
    'enabled': True, 'serverUrl': 'https://abs.example.com', 'libraryId': 'lib_p', 'folderId': 'fol_1',
    'syncSubscribed': False, 'syncYoutube': False, 'syncLocal': True,
    'maxEpisodesToKeep': 25, 'updateMaxEpisodes': True, 'enforceEpisodeLimit': True, 'removeOnDelete': True,
    'address': 'remote',
}


@pytest.fixture
def db(app_client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-abs')
    secrets_crypto.reset_cache()
    database = get_database()
    reset_sync_settings(database, 'abs_', ('abs_api_key',))
    database.abs_clear_all()
    yield database
    reset_sync_settings(database, 'abs_', ('abs_api_key',))
    database.abs_clear_all()
    secrets_crypto.reset_cache()


def _put(client, body):
    return client.put(URL, json=body, headers=csrf(client))


def _post(client, path, body=None):
    return client.post(URL + path, json=body, headers=csrf(client))


def _configure(client):
    assert _put(client, {'serverUrl': 'https://abs.example.com', 'apiKey': 'example-token'}).status_code == 200


def _result(**kw):
    base = dict(ok=True, status=200, kind='ok', detail='', data=1)
    base.update(kw)
    return Result(**base)


def test_get_shape_defaults_and_conformance(app_client, db):
    resp = app_client.get(URL)
    assert_response_conforms('get', '/settings/audiobookshelf', resp)
    body = resp.get_json()
    assert body['enabled'] is False and body['apiKeyConfigured'] is False
    assert body['syncSubscribed'] is True and body['syncLocal'] is False and body['maxEpisodesToKeep'] == 0
    assert body['updateMaxEpisodes'] is False and body['defaults']['updateMaxEpisodes'] is False
    assert body['enforceEpisodeLimit'] is False and body['defaults']['enforceEpisodeLimit'] is False
    assert body['removeOnDelete'] is False and body['feedAuthEnabled'] is False
    assert body['status']['state'] == 'off' and body['status']['counts'] == {'podcasts': 0, 'episodes': 0}
    assert body['defaults']['maxEpisodesToKeep'] == 0
    assert 'apiKey' not in body and 'apiKey' not in body['defaults']


def test_put_round_trips_every_field_and_never_returns_the_key(app_client, db):
    resp = _put(app_client, {**FULL, 'apiKey': 'example-token'})
    assert resp.status_code == 200, resp.get_json()
    assert_response_conforms('put', '/settings/audiobookshelf', resp)
    body = resp.get_json()
    for key, value in FULL.items():
        assert body[key] == value, key
    assert body['apiKeyConfigured'] is True
    assert 'example-token' not in resp.get_data(as_text=True)
    assert db.get_secret('abs_api_key') == 'example-token'
    assert secrets_crypto.is_ciphertext(db.get_setting('abs_api_key'))
    assert 'example-token' not in app_client.get(URL).get_data(as_text=True)


def test_get_body_is_accepted_by_put(app_client, db):
    _configure(app_client)
    body = app_client.get(URL).get_json()
    resp = _put(app_client, body)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()['apiKeyConfigured'] is True


def test_api_key_configured_is_false_when_it_cannot_be_decrypted(app_client, db, monkeypatch):
    _configure(app_client)
    monkeypatch.setattr(db, 'get_secret', lambda key: None)
    assert app_client.get(URL).get_json()['apiKeyConfigured'] is False


def test_put_subset_keeps_the_key_and_empty_or_null_clears_it(app_client, db):
    _configure(app_client)
    assert _put(app_client, {'maxEpisodesToKeep': 7}).get_json()['apiKeyConfigured'] is True
    assert _put(app_client, {'apiKey': ''}).get_json()['apiKeyConfigured'] is False
    _configure(app_client)
    assert _put(app_client, {'apiKey': None}).get_json()['apiKeyConfigured'] is False
    assert db.get_secret('abs_api_key') is None


def test_enabling_records_the_enable_time_only_on_the_transition(app_client, db):
    assert _put(app_client, {'enabled': True}).status_code == 200
    first = db.get_setting('abs_enabled_at')
    assert first and app_client.get(URL).get_json()['status']['enabledAt'] == first
    db.set_setting('abs_enabled_at', '2026-01-01T00:00:00Z')
    _put(app_client, {'enabled': True, 'maxEpisodesToKeep': 3})
    assert db.get_setting('abs_enabled_at') == '2026-01-01T00:00:00Z'
    _put(app_client, {'enabled': False})
    _put(app_client, {'enabled': True})
    assert db.get_setting('abs_enabled_at') != '2026-01-01T00:00:00Z'


def test_put_clears_error_and_retry_delay(app_client, db):
    db.set_setting('abs_next_attempt_at', '2999-01-01T00:00:00Z')
    db.set_setting('abs_last_error', 'token_refused')
    db.create_podcast('trim-podcast', 'https://example.com/trim.xml')
    db.abs_save_podcast('trim-podcast', 'li_1', 'lib_p', 'https://x/trim-podcast')
    db.abs_record_pushed('trim-podcast', ['e1'], trim=True)
    db.abs_delay_trim('trim-podcast', 'trim_refused', '2999-01-01T00:00:00Z')
    assert _put(app_client, {'maxEpisodesToKeep': 9}).status_code == 200
    trim = db.abs_pending_trims(['subscribed'])[0]
    assert trim['next_attempt_at'] is None and trim['last_error'] is None and trim['episode_ids'] == {'e1'}
    assert db.get_setting('abs_next_attempt_at') is None and db.get_setting('abs_last_error') is None


@pytest.mark.parametrize('payload,fragment', [
    ({'serverUrl': 'ftp://x.example.com', 'apiKey': 'k'}, 'https://'),
    ({'serverUrl': 'http://8.8.8.8', 'apiKey': 'k'}, 'HTTP'),
    ({'serverUrl': 'https://u:p@abs.example.com', 'apiKey': 'k'}, 'credentials'),
    ({'serverUrl': 5}, 'serverUrl'),
    ({'apiKey': 5}, 'apiKey'),
    ({'libraryId': 5}, 'libraryId'),
    ({'folderId': 'has space'}, 'folderId'),
    ({'enabled': 'yes'}, 'enabled'),
    ({'syncLocal': 1}, 'syncLocal'),
    ({'removeOnDelete': 'no'}, 'removeOnDelete'),
    ({'updateMaxEpisodes': 1}, 'updateMaxEpisodes'),
    ({'enforceEpisodeLimit': 1}, 'enforceEpisodeLimit'),
    ({'maxEpisodesToKeep': True}, 'maxEpisodesToKeep'),
    ({'maxEpisodesToKeep': 1001}, 'maxEpisodesToKeep'),
    ({'maxEpisodesToKeep': -1}, 'maxEpisodesToKeep'),
])
def test_put_validation_failures_write_nothing(app_client, db, payload, fragment):
    resp = _put(app_client, {'syncLocal': True, **payload})
    assert resp.status_code == 400
    assert fragment in resp.get_json()['error']
    assert app_client.get(URL).get_json()['syncLocal'] is False


def test_http_to_a_private_literal_is_accepted(app_client, db):
    resp = _put(app_client, {'serverUrl': 'http://192.168.1.5:13378', 'apiKey': 'k'})
    assert resp.status_code == 200 and resp.get_json()['serverUrl'] == 'http://192.168.1.5:13378'


def test_put_409_when_secret_write_is_rejected(app_client, db, monkeypatch):
    from utils.secret_writes import SecretWriteRejected

    def reject(*args, **kwargs):
        raise SecretWriteRejected('abs_api_key')
    monkeypatch.setattr('api.settings.audiobookshelf.set_or_clear_secret', reject)
    resp = _put(app_client, {'apiKey': 'x', 'maxEpisodesToKeep': 9})
    assert resp.status_code == 409 and resp.get_json()['error']
    assert app_client.get(URL).get_json()['maxEpisodesToKeep'] == 0


def test_put_409_when_crypto_is_unavailable(app_client, db, monkeypatch):
    monkeypatch.setattr('api.settings.audiobookshelf.crypto_available', lambda: False)
    assert _put(app_client, {'apiKey': 'x'}).status_code == 409


def test_changing_the_server_needs_the_key_again(app_client, db):
    _configure(app_client)
    resp = _put(app_client, {'serverUrl': 'https://other.example.com'})
    assert resp.status_code == 400
    assert resp.get_json()['error'] == 'Enter the API key again when changing the server.'
    assert _put(app_client, {'serverUrl': 'https://other.example.com', 'apiKey': 'new'}).status_code == 200
    assert db.get_secret('abs_api_key') == 'new'
    assert _put(app_client, {'serverUrl': 'https://OTHER.example.com/'}).status_code == 200


def test_clearing_the_server_clears_the_key(app_client, db):
    _configure(app_client)
    assert _put(app_client, {'serverUrl': ''}).status_code == 200
    assert db.get_secret('abs_api_key') is None


def test_feed_auth_enabled_reflects_setting(app_client, db):
    db.set_setting('feed_auth_enabled', 'true')
    try:
        assert app_client.get(URL).get_json()['feedAuthEnabled'] is True
    finally:
        db.set_setting('feed_auth_enabled', 'false')


def test_test_route_unconfigured(app_client, db):
    resp = _post(app_client, '/test')
    assert resp.status_code == 200
    assert_response_conforms('post', '/settings/audiobookshelf/test', resp)
    body = resp.get_json()
    assert body['ok'] is False and body['reachable'] is False and body['detail']


@pytest.mark.parametrize('result,ok,reachable,status,fragment', [
    (_result(data=2), True, True, 200, '2 podcast libraries'),
    (_result(data=1), True, True, 200, '1 podcast library.'),
    (_result(ok=False, status=403, kind='auth', detail=audiobookshelf_client.AUTH_DETAIL), False, True, 403, 'admin'),
    (_result(ok=False, status=200, kind='auth', detail=audiobookshelf_client.NOT_ADMIN_DETAIL), False, True, 200, 'must belong to an admin user'),
    (_result(ok=False, status=None, kind='invalid_url', detail='x'), False, False, None, 'not valid'),
    (_result(ok=False, status=None, kind='retry', detail='x'), False, False, None, 'reach'),
    (_result(ok=False, status=503, kind='retry', detail='x'), False, True, 503, '503'),
    (_result(ok=False, status=301, kind='redirect', detail='x'), False, True, 301, 'https instead of http'),
])
def test_test_route_maps_results(app_client, db, monkeypatch, result, ok, reachable, status, fragment):
    _configure(app_client)
    seen = {}

    def fake(server, token):
        seen['args'] = (server, token)
        return result
    monkeypatch.setattr(audiobookshelf_client, 'check_connection', fake)
    resp = _post(app_client, '/test')
    body = resp.get_json()
    assert resp.status_code == 200
    assert body['ok'] is ok and body['reachable'] is reachable and body.get('status') == status
    assert fragment in body['detail']
    assert 'example-token' not in resp.get_data(as_text=True)
    assert seen['args'] == ('https://abs.example.com', 'example-token')


def test_test_route_uses_unsaved_values_but_never_sends_the_saved_key_elsewhere(app_client, db, monkeypatch):
    seen = []
    monkeypatch.setattr(audiobookshelf_client, 'check_connection', lambda s, t: seen.append((s, t)) or _result())
    assert _post(app_client, '/test', {'serverUrl': 'https://new.example.com', 'apiKey': 'draft'}).get_json()['ok']
    assert seen == [('https://new.example.com', 'draft')]
    _configure(app_client)
    body = _post(app_client, '/test', {'serverUrl': 'https://elsewhere.example.com'}).get_json()
    assert body['ok'] is False and 'API key' in body['detail'] and len(seen) == 1
    assert _post(app_client, '/test', {'apiKey': 'draft2'}).get_json()['ok']
    assert seen[-1] == ('https://abs.example.com', 'draft2')
    bad = _post(app_client, '/test', {'serverUrl': 'http://8.8.8.8', 'apiKey': 'k'}).get_json()
    assert bad['ok'] is False and 'HTTP' in bad['detail']


def test_libraries_route(app_client, db, monkeypatch):
    resp = app_client.get(URL + '/libraries')
    assert resp.status_code == 400 and resp.get_json()['error']
    _configure(app_client)
    libraries = [{'id': 'lib_p', 'name': 'Podcasts', 'folders': [{'id': 'fol_1', 'path': '/podcasts'}]}]
    monkeypatch.setattr(audiobookshelf_client, 'list_podcast_libraries', lambda *a: _result(data=libraries))
    resp = app_client.get(URL + '/libraries')
    assert resp.status_code == 200 and resp.get_json() == {'libraries': libraries}
    assert_response_conforms('get', '/settings/audiobookshelf/libraries', resp)
    monkeypatch.setattr(audiobookshelf_client, 'list_podcast_libraries',
                        lambda *a: _result(ok=False, status=403, kind='auth', detail=audiobookshelf_client.AUTH_DETAIL))
    resp = app_client.get(URL + '/libraries')
    assert resp.status_code == 502 and 'admin' in resp.get_json()['error']


def test_sync_route(app_client, db, monkeypatch):
    out = {'ran': True, 'ok': True, 'detail': 'ok', 'created': 1, 'pushed': 2, 'updated': 0, 'removed': 0, 'trimmed': 0}
    monkeypatch.setattr(audiobookshelf_sync, 'reconcile', lambda d: out)
    resp = _post(app_client, '/sync')
    assert resp.status_code == 200 and resp.get_json() == out
    assert_response_conforms('post', '/settings/audiobookshelf/sync', resp)
    monkeypatch.undo()
    off = _post(app_client, '/sync')
    assert off.get_json()['ran'] is False and off.get_json()['detail'] == 'disabled'
    assert_response_conforms('post', '/settings/audiobookshelf/sync', off)
    monkeypatch.setattr(audiobookshelf_sync, 'reconcile', lambda d: {**out, 'ran': False, 'detail': 'already running'})
    resp = _post(app_client, '/sync')
    assert resp.status_code == 409 and resp.get_json()['error'] == 'A sync is already running.'


def test_unauthenticated_requests_are_refused(app_client, db):
    from werkzeug.security import generate_password_hash
    db.set_setting('app_password', generate_password_hash('abs-test-password-1', method='scrypt'))
    try:
        for method, path in (('get', ''), ('put', ''), ('post', '/test'), ('get', '/libraries'), ('post', '/sync')):
            resp = getattr(app_client, method)(URL + path)
            assert resp.status_code in (401, 403), (method, path)
    finally:
        db.set_setting('app_password', '')


def test_feed_opt_out_is_read_and_written(app_client, db):
    slug = 'abs-optout-feed'
    db.create_podcast(slug, 'https://up.example.com/abs.xml', 'Opt Out')
    try:
        assert app_client.get(f'/api/v1/feeds/{slug}').get_json()['audiobookshelfSyncExcluded'] is False
        resp = app_client.patch(f'/api/v1/feeds/{slug}', json={'audiobookshelfSyncExcluded': True}, headers=csrf(app_client))
        assert resp.status_code == 200, resp.get_json()
        assert resp.get_json()['audiobookshelfSyncExcluded'] is True
        listed = next(f for f in app_client.get('/api/v1/feeds').get_json()['feeds'] if f['slug'] == slug)
        assert listed['audiobookshelfSyncExcluded'] is True
        got = app_client.get(f'/api/v1/feeds/{slug}')
        assert_response_conforms('get', '/feeds/{slug}', got)
        assert got.get_json()['audiobookshelfSyncExcluded'] is True
        bad = app_client.patch(f'/api/v1/feeds/{slug}', json={'audiobookshelfSyncExcluded': None}, headers=csrf(app_client))
        assert bad.status_code == 400
    finally:
        db.delete_podcast(slug)


def test_address_defaults_to_local_and_accepts_only_known_values(app_client, db):
    body = app_client.get(URL).get_json()
    assert body['address'] == 'local' and body['defaults']['address'] == 'local'
    assert body['status']['warning'] is None
    assert _put(app_client, {'address': 'sideways'}).status_code == 400
    resp = _put(app_client, {'address': 'remote'})
    assert resp.status_code == 200 and resp.get_json()['address'] == 'remote'
    assert _put(app_client, {'address': 'local'}).get_json()['address'] == 'local'


def test_a_remote_address_without_culvert_shows_the_warning_when_enabled(app_client, db):
    _put(app_client, {'address': 'remote'})
    assert app_client.get(URL).get_json()['status']['warning'] is None
    db.set_setting('abs_enabled', 'true', is_default=False)
    assert app_client.get(URL).get_json()['status']['warning'] == 'culvert_inactive'
    assert_response_conforms('get', '/settings/audiobookshelf', app_client.get(URL))
