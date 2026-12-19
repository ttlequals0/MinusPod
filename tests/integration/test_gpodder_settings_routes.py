"""gPodder sync settings routes."""
import pytest
from werkzeug.security import generate_password_hash

import gpodder_client
import secrets_crypto
from api import get_database
from tests.integration.fingerprint_helpers import csrf
from tests.sync_helpers import reset_sync_settings
from tests.integration.openapi_conformance import assert_response_conforms

URL = '/api/v1/settings/gpodder'
FULL = {
    'enabled': True, 'serverUrl': 'https://sync.example.com', 'username': 'alice', 'deviceId': 'minuspod',
    'targetDevices': ['phone'], 'syncSubscribed': False, 'syncYoutube': False, 'syncLocal': True,
    'syncRecents': True, 'replaceOriginals': True, 'address': 'remote', 'settleSeconds': 5, 'fullCheckHours': 12,
}


@pytest.fixture
def db(app_client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-gpodder')
    secrets_crypto.reset_cache()
    database = get_database()
    reset_sync_settings(database, 'gpodder_', ('gpodder_password',))
    database.gpodder_clear_pushed()
    yield database
    reset_sync_settings(database, 'gpodder_', ('gpodder_password',))
    database.gpodder_clear_pushed()
    secrets_crypto.reset_cache()


def _put(client, body):
    return client.put(URL, json=body, headers=csrf(client))


def _post(client, path):
    return client.post(URL + path, headers=csrf(client))


def test_get_shape_defaults_and_conformance(app_client, db):
    resp = app_client.get(URL)
    assert_response_conforms('get', '/settings/gpodder', resp)
    body = resp.get_json()
    assert body['enabled'] is False and body['passwordConfigured'] is False
    assert body['deviceId'] == 'minuspod' and body['targetDevices'] == []
    assert body['settleSeconds'] == 30 and body['fullCheckHours'] == 24
    assert body['feedAuthEnabled'] is False
    assert body['status']['state'] == 'off'
    assert body['defaults']['deviceId'] == 'minuspod' and body['defaults']['settleSeconds'] == 30
    assert 'password' not in body and 'password' not in body['defaults']


def test_put_round_trips_every_field_and_never_returns_password(app_client, db):
    resp = _put(app_client, {**FULL, 'password': 'hunter2'})
    assert resp.status_code == 200, resp.get_json()
    assert_response_conforms('put', '/settings/gpodder', resp)
    body = resp.get_json()
    for key, value in FULL.items():
        assert body[key] == value, key
    assert body['passwordConfigured'] is True
    assert 'hunter2' not in resp.get_data(as_text=True)
    assert db.get_secret('gpodder_password') == 'hunter2'
    assert 'hunter2' not in app_client.get(URL).get_data(as_text=True)


def test_put_subset_keeps_password_and_empty_string_clears_it(app_client, db):
    _put(app_client, {'password': 'hunter2', 'username': 'alice'})
    assert _put(app_client, {'settleSeconds': 7}).get_json()['passwordConfigured'] is True
    assert _put(app_client, {'password': ''}).get_json()['passwordConfigured'] is False
    assert db.get_secret('gpodder_password') is None


def test_put_empty_url_clears_and_enabled_with_empty_url_is_saved(app_client, db):
    _configure(app_client)
    body = _put(app_client, {'serverUrl': '', 'enabled': True}).get_json()
    assert body['serverUrl'] == '' and body['enabled'] is True
    assert body['status']['state'] == 'blocked'
    assert body['passwordConfigured'] is False


@pytest.mark.parametrize('payload,fragment', [
    ({'serverUrl': 'ftp://x.example.com'}, 'https://'),
    ({'serverUrl': 'http://sync.example.com'}, 'HTTP'),
    ({'serverUrl': 'https://u:p@sync.example.com'}, 'credentials'),
    ({'serverUrl': 5}, 'serverUrl'),
    ({'username': 'a:b'}, 'username'),
    ({'username': 5}, 'username'),
    ({'password': 5}, 'password'),
    ({'targetDevices': 'phone'}, 'targetDevices'),
    ({'targetDevices': '["phone"]'}, 'targetDevices'),
    ({'targetDevices': ['ok', 'bad id!']}, 'targetDevices'),
    ({'deviceId': 5}, 'deviceId'),
    ({'enabled': 'yes'}, 'enabled'),
    ({'syncLocal': 1}, 'syncLocal'),
    ({'settleSeconds': True}, 'settleSeconds'),
    ({'fullCheckHours': 'x'}, 'fullCheckHours'),
])
def test_put_validation_failures_write_nothing(app_client, db, payload, fragment):
    resp = _put(app_client, {'syncRecents': True, **payload})
    assert resp.status_code == 400
    assert fragment in resp.get_json()['error']
    assert app_client.get(URL).get_json()['syncRecents'] is False


def test_put_409_when_secret_write_rejected(app_client, db, monkeypatch):
    def reject(*args, **kwargs):
        from utils.secret_writes import SecretWriteRejected
        raise SecretWriteRejected('gpodder_password')
    monkeypatch.setattr('api.settings.gpodder.set_or_clear_secret', reject)
    resp = _put(app_client, {'password': 'x', 'settleSeconds': 9})
    assert resp.status_code == 409 and resp.get_json()['error']
    assert app_client.get(URL).get_json()['settleSeconds'] == 30


def test_put_bumps_change_counter_and_clears_next_attempt(app_client, db):
    db.set_setting('gpodder_next_attempt_at', '2999-01-01T00:00:00Z')
    before = db.get_setting_int('gpodder_change_seq')
    assert _put(app_client, {'settleSeconds': 9}).status_code == 200
    assert db.get_setting_int('gpodder_change_seq') == before + 1
    assert db.get_setting('gpodder_next_attempt_at') is None


def test_put_failure_does_not_bump(app_client, db):
    before = db.get_setting_int('gpodder_change_seq')
    assert _put(app_client, {'settleSeconds': 999}).status_code == 400
    assert db.get_setting_int('gpodder_change_seq') == before


def test_feed_auth_enabled_reflects_setting(app_client, db):
    db.set_setting('feed_auth_enabled', 'true')
    try:
        assert app_client.get(URL).get_json()['feedAuthEnabled'] is True
    finally:
        db.set_setting('feed_auth_enabled', 'false')


def _configure(client):
    assert _put(client, {'serverUrl': 'https://sync.example.com', 'username': 'alice',
                         'password': 'hunter2'}).status_code == 200


def _result(**kw):
    base = dict(ok=True, status=200, kind='ok', detail='', data=[])
    base.update(kw)
    return gpodder_client.Result(**base)


def test_test_route_unconfigured(app_client, db):
    resp = _post(app_client, '/test')
    assert resp.status_code == 200
    assert_response_conforms('post', '/settings/gpodder/test', resp)
    body = resp.get_json()
    assert body['ok'] is False and body['reachable'] is False and body['detail']


@pytest.mark.parametrize('result,ok,reachable,status,fragment', [
    (_result(data=[{'id': 'phone', 'caption': 'P', 'type': 'mobile'}]), True, True, 200, 'Connected'),
    (_result(ok=False, status=401, kind='auth', detail='HTTP 401'), False, True, 401, 'username or password'),
    (_result(ok=False, status=None, kind='invalid_url', detail='x'), False, False, None, 'not valid'),
    (_result(ok=False, status=None, kind='retry', detail='request failed: ConnectTimeout'), False, False, None, 'reach'),
    (_result(ok=False, status=503, kind='retry', detail='HTTP 503'), False, True, 503, '503'),
    (_result(ok=False, status=301, kind='redirect', detail='HTTP 301'), False, True, 301, 'https instead of http'),
    (_result(ok=False, status=None, kind='redirect', detail='redirected'), False, True, None, 'redirected the request'),
])
def test_test_route_maps_results(app_client, db, monkeypatch, result, ok, reachable, status, fragment):
    _configure(app_client)
    seen = {}

    def fake(server, username, password):
        seen['args'] = (server, username, password)
        return result
    monkeypatch.setattr(gpodder_client, 'list_devices', fake)
    resp = _post(app_client, '/test')
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['ok'] is ok and body['reachable'] is reachable and body.get('status') == status
    assert fragment in body['detail']
    assert 'hunter2' not in resp.get_data(as_text=True)
    assert seen['args'] == ('https://sync.example.com', 'alice', 'hunter2')


def test_devices_route(app_client, db, monkeypatch):
    resp = app_client.get(URL + '/devices')
    assert resp.status_code == 400 and resp.get_json()['error']
    _configure(app_client)
    devices = [{'id': 'phone', 'caption': 'Phone', 'type': 'mobile'}]
    monkeypatch.setattr(gpodder_client, 'list_devices', lambda *a: _result(data=devices))
    resp = app_client.get(URL + '/devices')
    assert resp.status_code == 200 and resp.get_json() == {'devices': devices}
    monkeypatch.setattr(gpodder_client, 'list_devices',
                        lambda *a: _result(ok=False, status=401, kind='auth', detail='HTTP 401'))
    resp = app_client.get(URL + '/devices')
    assert resp.status_code == 502 and 'username or password' in resp.get_json()['error']


def test_sync_route(app_client, db, monkeypatch):
    import gpodder_sync
    out = {'ran': False, 'ok': False, 'detail': 'not_configured', 'devices': {}}
    monkeypatch.setattr(gpodder_sync, 'reconcile', lambda d: out)
    resp = _post(app_client, '/sync')
    assert resp.status_code == 200 and resp.get_json() == out
    assert_response_conforms('post', '/settings/gpodder/sync', resp)
    monkeypatch.setattr(gpodder_sync, 'reconcile',
                        lambda d: {'ran': False, 'ok': False, 'detail': 'already running', 'devices': {}})
    resp = _post(app_client, '/sync')
    assert resp.status_code == 409 and resp.get_json()['error'] == 'A sync is already running.'


def test_unauthenticated_requests_are_refused(app_client, db):
    db.set_setting('app_password', generate_password_hash('gpodder-test-password-1', method='scrypt'))
    try:
        for method, path in (('get', ''), ('put', ''), ('post', '/test'), ('get', '/devices'), ('post', '/sync')):
            resp = getattr(app_client, method)(URL + path)
            assert resp.status_code in (401, 403), (method, path)
    finally:
        db.set_setting('app_password', '')


def test_put_changing_server_or_username_needs_the_password_again(app_client, db):
    _configure(app_client)
    for body in ({'serverUrl': 'https://other.example.com'}, {'username': 'bob'},
                 {'username': 'bob', 'password': '  '}):
        resp = _put(app_client, body)
        assert resp.status_code == 400
        assert resp.get_json()['error'] == 'Enter the password again when changing the server or username.'
    assert app_client.get(URL).get_json()['username'] == 'alice'
    resp = _put(app_client, {'username': 'bob', 'password': 'new-pw'})
    assert resp.status_code == 200 and db.get_secret('gpodder_password') == 'new-pw'
    assert _put(app_client, {'serverUrl': 'https://sync.example.com/', 'username': 'bob'}).status_code == 200


def test_put_clearing_server_clears_the_saved_password(app_client, db):
    _configure(app_client)
    assert _put(app_client, {'serverUrl': ''}).status_code == 200
    assert db.get_secret('gpodder_password') is None


def test_put_saves_the_normalised_server_url(app_client, db):
    resp = _put(app_client, {'serverUrl': 'HTTPS://Sync.Example.com/base//', 'username': 'a', 'password': 'p'})
    assert resp.get_json()['serverUrl'] == 'https://sync.example.com/base'


def test_put_target_devices_dedupe_drop_own_and_cap(app_client, db):
    body = _put(app_client, {'deviceId': 'me', 'targetDevices': ['a', 'me', 'a', 'b']}).get_json()
    assert body['targetDevices'] == ['a', 'b']
    twenty = [f'd{i}' for i in range(20)]
    assert _put(app_client, {'targetDevices': twenty + ['d0']}).get_json()['targetDevices'] == twenty
    resp = _put(app_client, {'targetDevices': twenty + ['extra']})
    assert resp.status_code == 400
    assert resp.get_json()['error'] == 'targetDevices can hold at most 20 devices.'


def test_sync_route_real_response_shape_conforms(app_client, db, monkeypatch):
    import gpodder_sync
    monkeypatch.setenv('BASE_URL', 'https://pods.example.com')
    _configure(app_client)
    _put(app_client, {'enabled': True})
    monkeypatch.setattr(gpodder_client, 'register_device', lambda *a, **k: _result())
    monkeypatch.setattr(gpodder_client, 'upload_changes', lambda *a, **k: _result(data={}))
    resp = _post(app_client, '/sync')
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['ran'] is True and body['detail'] == 'ok'
    assert set(body['devices']['minuspod']) == {'added', 'removed', 'error'}
    assert_response_conforms('post', '/settings/gpodder/sync', resp)
    _put(app_client, {'enabled': False})
    off = _post(app_client, '/sync')
    assert off.get_json() == {'ran': False, 'ok': False, 'detail': 'disabled', 'devices': {}}
    assert_response_conforms('post', '/settings/gpodder/sync', off)
    assert gpodder_sync.status(db)['state'] == 'off'


def test_address_defaults_to_local_and_accepts_only_known_values(app_client, db):
    body = app_client.get(URL).get_json()
    assert body['address'] == 'local' and body['defaults']['address'] == 'local'
    assert body['status']['warning'] is None
    assert _put(app_client, {'address': 'sideways'}).status_code == 400
    assert _put(app_client, {'address': True}).status_code == 400
    resp = _put(app_client, {'address': 'remote'})
    assert resp.status_code == 200 and resp.get_json()['address'] == 'remote'
    assert get_database().get_setting_int('gpodder_change_seq') > 0  # a save makes the next run re-push
    assert _put(app_client, {'address': 'local'}).get_json()['address'] == 'local'


def test_a_remote_address_without_culvert_shows_the_warning_when_enabled(app_client, db):
    _put(app_client, {'address': 'remote'})
    assert app_client.get(URL).get_json()['status']['warning'] is None  # off: nothing to warn about
    db.set_setting('gpodder_enabled', 'true', is_default=False)
    status = app_client.get(URL).get_json()['status']
    assert status['warning'] == 'culvert_inactive'
    assert_response_conforms('get', '/settings/gpodder', app_client.get(URL))
