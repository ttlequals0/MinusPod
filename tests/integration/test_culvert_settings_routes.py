"""Culvert settings routes, the address on feed objects and the OPML address option."""
import json

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.integration.openapi_conformance import assert_response_conforms

_test_data_dir = bootstrap('culvert_routes_test_', secret_key='culvert-routes-test-secret')

import secrets_crypto  # noqa: E402
from api import limiter  # noqa: E402
from culvert_identity import IDENTITY_KEYS, IdentityState, load_identity  # noqa: E402
from culvert_slug import slug_hash  # noqa: E402
from database import Database  # noqa: E402
from main_app import app  # noqa: E402
from utils.time import utc_now_iso  # noqa: E402

PW = 'correct-password-123456'
URL = '/api/v1/settings/culvert'
SLUG = 'example-podcast'
ADMIN_ROUTES = (
    ('post', URL + '/enable', None),
    ('post', URL + '/disable', None),
    ('put', URL + '/server-url', {'serverUrl': 'https://relay.example.com'}),
    ('post', URL + '/reset-address', {'confirm': True}),
    ('post', URL + '/rotate-secret', None),
)


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-culvert-routes')
    secrets_crypto.reset_cache()
    d = Database()
    conn = d.get_connection()
    conn.execute("DELETE FROM api_tokens")
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    app.config['TESTING'] = True
    limiter.enabled = False
    d.create_podcast(SLUG, 'https://example.com/feed.xml', title='Example Show')
    yield d
    d.delete_podcast(SLUG)
    for key in (*IDENTITY_KEYS, 'culvert_enabled', 'culvert_server_url', 'feed_auth_enabled', 'feed_auth_key',
                'culvert_status', 'culvert_rotate_request'):
        d.clear_setting(key)
    d.set_setting('app_password', '')
    conn.execute("DELETE FROM api_tokens")
    conn.commit()
    limiter.enabled = True
    secrets_crypto.reset_cache()


@pytest.fixture
def client(db):
    c = app.test_client()
    assert c.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    return c


def csrf(client):
    return {'X-CSRF-Token': client.get_cookie('minuspod_csrf').value}


def post(client, path, body=None):
    return client.post(URL + path, json=body, headers=csrf(client))


def put(client, path, body):
    return client.put(URL + path, json=body, headers=csrf(client))


def ident(db):
    return load_identity(db)


def test_read_reports_the_default_state_and_no_secrets(client, db):
    resp = client.get(URL)
    assert_response_conforms('get', '/settings/culvert', resp)
    body = resp.get_json()
    assert body['enabled'] is False and body['active'] is False
    assert body['identityExists'] is False and body['identityState'] == 'missing'
    assert body['serverUrl'] == body['defaultServerUrl'] == 'https://culvert.minuspod.app'
    assert body['cryptoReady'] is True


def test_enable_creates_the_address_and_turns_authenticated_feeds_on(client, db):
    assert db.get_setting_bool('feed_auth_enabled', False) is False
    resp = post(client, '/enable')
    assert resp.status_code == 200, resp.get_json()
    assert_response_conforms('post', '/settings/culvert/enable', resp)
    body = resp.get_json()
    assert body['enabled'] and body['active'] and body['identityState'] == 'ok'
    assert body['feedAuthTurnedOn'] is True and body['feedAuthEnabled'] is True
    key = db.get_setting('feed_auth_key')
    assert key and len(key) == 64
    result = ident(db)
    assert result.state is IdentityState.OK
    text = resp.get_data(as_text=True)
    assert not any(value in text for value in result.identity)


def test_enable_is_idempotent_and_keeps_an_existing_key(client, db):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', 'b' * 64, is_default=False)
    first = post(client, '/enable').get_json()
    values = ident(db).identity
    second = post(client, '/enable').get_json()
    assert first['feedAuthTurnedOn'] is False and second['feedAuthTurnedOn'] is False
    assert ident(db).identity == values
    assert db.get_setting('feed_auth_key') == 'b' * 64


def test_enable_mints_a_missing_key_without_reporting_feed_auth_turned_on(client, db):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', '', is_default=False)
    body = post(client, '/enable').get_json()
    assert body['feedAuthTurnedOn'] is False
    assert len(db.get_setting('feed_auth_key')) == 64


def test_enable_needs_secret_encryption(client, db, monkeypatch):
    monkeypatch.delenv('MINUSPOD_MASTER_PASSPHRASE')
    secrets_crypto.reset_cache()
    resp = post(client, '/enable')
    assert resp.status_code == 409 and resp.get_json()['code'] == 'crypto_unavailable'
    assert db.get_setting('culvert_enabled') in (None, 'false')
    assert ident(db).state is IdentityState.MISSING
    assert db.get_setting_bool('feed_auth_enabled', False) is False


def test_enable_with_a_partial_address_generates_nothing(client, db):
    db.set_secret('culvert_route_token', 'a' * 64)
    resp = post(client, '/enable')
    assert resp.status_code == 409 and resp.get_json()['code'] == 'identity_partial'
    assert db.get_setting('culvert_slug_key') is None and db.get_setting('culvert_instance_secret') is None
    assert db.get_setting_bool('culvert_enabled', False) is False
    assert db.get_setting_bool('feed_auth_enabled', False) is False


def test_enable_with_an_unreadable_address_generates_nothing(client, db):
    for key in IDENTITY_KEYS:
        db.set_setting(key, 'not-a-ciphertext', is_default=False)
    resp = post(client, '/enable')
    assert resp.status_code == 409 and resp.get_json()['code'] == 'identity_unreadable'
    assert db.get_setting('culvert_route_token') == 'not-a-ciphertext'
    assert db.get_setting_bool('culvert_enabled', False) is False


def test_disable_keeps_the_address(client, db):
    post(client, '/enable')
    values = ident(db).identity
    resp = post(client, '/disable')
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['enabled'] is False and body['active'] is False and body['identityState'] == 'ok'
    assert ident(db).identity == values
    assert post(client, '/enable').get_json()['active'] is True
    assert ident(db).identity == values


def test_feed_auth_cannot_be_turned_off_while_culvert_is_on(client, db):
    post(client, '/enable')
    resp = client.put('/api/v1/settings/ad-detection', json={'feedAuthEnabled': False}, headers=csrf(client))
    assert resp.status_code == 409 and resp.get_json()['code'] == 'feed_auth_required_by_culvert'
    assert db.get_setting_bool('feed_auth_enabled', False) is True
    post(client, '/disable')
    resp = client.put('/api/v1/settings/ad-detection', json={'feedAuthEnabled': False}, headers=csrf(client))
    assert resp.status_code == 200
    assert db.get_setting_bool('feed_auth_enabled', False) is False


def test_a_rejected_feed_auth_change_persists_nothing_else(client, db):
    post(client, '/enable')
    before = db.get_setting('max_feed_episodes')
    resp = client.put('/api/v1/settings/ad-detection', headers=csrf(client),
                      json={'feedAuthEnabled': False, 'maxFeedEpisodes': 77})
    assert resp.status_code == 409
    assert db.get_setting('max_feed_episodes') == before


def test_server_url_with_no_address_is_just_saved(client, db):
    resp = put(client, '/server-url', {'serverUrl': 'https://relay.example.com'})
    assert resp.status_code == 200
    assert resp.get_json()['serverUrl'] == 'https://relay.example.com'
    assert ident(db).state is IdentityState.MISSING


@pytest.mark.parametrize('value', ['http://relay.example.com', 'ftp://relay.example.com', 'https://user:pw@relay.example.com',
                                   'https://relay.example.com?x=1', '', None, 5])
def test_server_url_is_validated(client, db, value):
    resp = put(client, '/server-url', {'serverUrl': value})
    assert resp.status_code == 400 and resp.get_json()['code'] == 'invalid_server_url'


def test_a_different_server_needs_confirm_and_creates_a_new_address(client, db):
    post(client, '/enable')
    old = ident(db).identity
    resp = put(client, '/server-url', {'serverUrl': 'https://relay.example.com'})
    assert resp.status_code == 409 and resp.get_json()['code'] == 'reset_required'
    assert db.get_setting('culvert_server_url') in (None, 'https://culvert.minuspod.app')
    assert ident(db).identity == old
    resp = put(client, '/server-url', {'serverUrl': 'https://relay.example.com', 'confirm': True})
    assert resp.status_code == 200 and resp.get_json()['serverUrl'] == 'https://relay.example.com'
    new = ident(db).identity
    assert all(a != b for a, b in zip(old, new, strict=True))


def test_the_same_server_keeps_the_address(client, db):
    post(client, '/enable')
    old = ident(db).identity
    resp = put(client, '/server-url', {'serverUrl': 'https://culvert.minuspod.app/'})
    assert resp.status_code == 200
    assert ident(db).identity == old


def test_reset_address_needs_confirm_and_replaces_every_value(client, db):
    post(client, '/enable')
    old = ident(db).identity
    for body in (None, {}, {'confirm': 'yes'}, {'confirm': False}):
        resp = post(client, '/reset-address', body)
        assert resp.status_code == 400 and resp.get_json()['code'] == 'confirm_required'
    assert ident(db).identity == old
    resp = post(client, '/reset-address', {'confirm': True})
    assert resp.status_code == 200
    assert_response_conforms('post', '/settings/culvert/reset-address', resp)
    assert all(a != b for a, b in zip(old, ident(db).identity, strict=True))


def test_reset_address_repairs_a_partial_address(client, db):
    db.set_secret('culvert_route_token', 'a' * 64)
    assert post(client, '/reset-address', {'confirm': True}).get_json()['identityState'] == 'ok'


def test_reset_needs_secret_encryption(client, db, monkeypatch):
    monkeypatch.delenv('MINUSPOD_MASTER_PASSPHRASE')
    secrets_crypto.reset_cache()
    resp = post(client, '/reset-address', {'confirm': True})
    assert resp.status_code == 409 and resp.get_json()['code'] == 'crypto_unavailable'


def test_a_token_can_read_but_not_change_culvert(client, db):
    token = client.post('/api/v1/auth/tokens', json={'name': 'home'}, headers=csrf(client)).get_json()['token']
    bearer = {'Authorization': f'Bearer {token}'}
    other = app.test_client()
    assert other.get(URL, headers=bearer).status_code == 200
    for method, path, body in ADMIN_ROUTES:
        resp = other.open(path, method=method.upper(), json=body, headers=bearer)
        assert resp.status_code == 403, path
    assert db.get_setting_bool('culvert_enabled', False) is False


def test_feed_objects_carry_both_addresses(client, db):
    listed = client.get('/api/v1/feeds').get_json()['feeds']
    assert listed[0]['remoteFeedUrl'] is None
    post(client, '/enable')
    key = db.get_setting('feed_auth_key')
    address = ident(db).identity
    expected = f'https://culvert.minuspod.app/r/{address.route_token}/{slug_hash(address.slug_key, SLUG)}?key={key}'
    local = None
    for source in (client.get('/api/v1/feeds').get_json()['feeds'][0], client.get(f'/api/v1/feeds/{SLUG}').get_json()):
        assert source['remoteFeedUrl'] == expected
        assert source['feedUrl'] != expected and source['feedUrl'].endswith(f'/{SLUG}?key={key}')
        local = source['feedUrl']
    assert local
    resp = client.get(f'/api/v1/feeds/{SLUG}')
    assert_response_conforms('get', '/feeds/{slug}', resp)
    post(client, '/disable')
    assert client.get(f'/api/v1/feeds/{SLUG}').get_json()['remoteFeedUrl'] is None


def test_the_settings_payload_carries_no_opml_address(client, db):
    post(client, '/enable')
    payload = client.get('/api/v1/settings').get_json()
    assert not {k for k in payload if 'opml' in k.lower()}


def test_opml_export_defaults_to_local_and_remote_needs_an_active_culvert(client, db):
    resp = client.get('/api/v1/feeds/export-opml?mode=modified')
    assert resp.status_code == 200 and 'culvert' not in resp.get_data(as_text=True)
    resp = client.get('/api/v1/feeds/export-opml?mode=modified&address=remote')
    assert resp.status_code == 409 and resp.get_json()['code'] == 'culvert_not_active'
    assert client.get('/api/v1/feeds/export-opml?mode=modified&address=sideways').status_code == 400


def test_opml_export_can_write_remote_addresses(client, db):
    post(client, '/enable')
    address = ident(db).identity
    key = db.get_setting('feed_auth_key')
    base = f'https://culvert.minuspod.app/r/{address.route_token}'
    resp = client.get('/api/v1/feeds/export-opml?mode=modified&address=remote')
    assert resp.status_code == 200
    assert 'attachment' in resp.headers['Content-Disposition']
    text = resp.get_data(as_text=True)
    assert f'xmlUrl="{base}/{slug_hash(address.slug_key, SLUG)}?key={key}"' in text
    assert SLUG not in text.replace('Example Show', '')
    posted = client.post('/api/v1/feeds/export-opml?mode=modified&address=remote', json={'slugs': [SLUG]},
                         headers=csrf(client))
    assert posted.status_code == 200 and base in posted.get_data(as_text=True)
    local = client.get('/api/v1/feeds/export-opml?mode=modified').get_data(as_text=True)
    assert base not in local and f'/{SLUG}?key={key}' in local
    assert client.get('/api/v1/feeds/export-opml?mode=original&address=remote').status_code == 400


def test_enable_mints_the_key_when_feed_auth_is_on_without_one(client, db):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    assert not db.get_setting('feed_auth_key')
    post(client, '/enable')
    assert len(db.get_setting('feed_auth_key')) == 64


def publish(db, **fields):
    body = {'state': 'connected', 'lastError': None, 'lastConnectedAt': '2026-01-01T00:00:00Z',
            'idleExpiryDays': 30, 'rotationPending': False, 'identity': 'f' * 16, 'observedAt': utc_now_iso()}
    db.set_setting('culvert_status', json.dumps({**body, **fields}))


def test_status_is_reported_without_a_leader_report(client, db):
    assert client.get(URL).get_json()['status']['state'] == 'disabled'
    post(client, '/enable')
    status = client.get(URL).get_json()['status']
    assert status['state'] == 'unknown' and status['rotation'] is None


def test_status_comes_from_the_leader_row_and_carries_no_digest(client, db):
    post(client, '/enable')
    publish(db, state='offline', lastError='connect_OSError')
    resp = client.get(URL)
    assert_response_conforms('get', '/settings/culvert', resp)
    status = resp.get_json()['status']
    assert status['state'] == 'offline' and status['lastError'] == 'connect_OSError'
    assert status['idleExpiryDays'] == 30 and status['expiresAt'] is None
    assert 'f' * 16 not in resp.get_data(as_text=True)


def test_disabled_status_reports_when_the_address_expires(client, db):
    post(client, '/enable')
    publish(db, state='disabled')
    post(client, '/disable')
    status = client.get(URL).get_json()['status']
    assert status['state'] == 'disabled'
    assert status['expiresAt'] == '2026-01-31T00:00:00Z'


@pytest.mark.parametrize('days', [10**9, 10**18, 2**70])
def test_stored_huge_idle_expiry_does_not_break_the_status_routes(client, db, days):
    post(client, '/enable')
    publish(db, state='disabled', idleExpiryDays=days)
    post(client, '/disable')
    for path in (URL, '/api/v1/system/status'):
        resp = client.get(path)
        assert resp.status_code == 200
    status = client.get(URL).get_json()['status']
    assert status['idleExpiryDays'] == 3650
    assert status['expiresAt'] is not None


def test_rotate_secret_needs_a_connected_leader(client, db):
    post(client, '/enable')
    resp = post(client, '/rotate-secret')
    assert resp.status_code == 409 and resp.get_json()['code'] == 'not_connected'
    publish(db, state='reconnecting')
    assert post(client, '/rotate-secret').get_json()['code'] == 'not_connected'


def test_rotate_secret_queues_one_request_for_the_leader(client, db):
    post(client, '/enable')
    publish(db)
    resp = post(client, '/rotate-secret')
    assert resp.status_code == 202
    assert_response_conforms('post', '/settings/culvert/rotate-secret', resp, 202)
    assert resp.get_json()['status']['rotation']['status'] == 'pending'
    again = post(client, '/rotate-secret')
    assert again.status_code == 409 and again.get_json()['code'] == 'rotation_busy'


def test_system_status_carries_the_culvert_connection(client, db):
    resp = client.get('/api/v1/system/status')
    assert_response_conforms('get', '/system/status', resp)
    assert resp.get_json()['culvert']['enabled'] is False
    assert resp.get_json()['culvert']['status']['state'] == 'disabled'
    post(client, '/enable')
    publish(db, state='offline', lastError='connect_OSError')
    resp = client.get('/api/v1/system/status')
    assert_response_conforms('get', '/system/status', resp)
    culvert = resp.get_json()['culvert']
    assert culvert['enabled'] is True and culvert['status']['state'] == 'offline'
    assert culvert['status'] == client.get(URL).get_json()['status']
    assert 'f' * 16 not in resp.get_data(as_text=True)


def test_concurrent_enable_before_server_transaction_requires_confirmation(client, db, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager

    from culvert_identity import ensure_identity

    entered = threading.Event()
    enabled = threading.Event()
    request_thread = threading.get_ident()
    transaction = db.settings_transaction

    @contextmanager
    def gated_transaction():
        if threading.get_ident() == request_thread:
            entered.set()
            assert enabled.wait(5)
        with transaction() as connection:
            yield connection

    def enable_concurrently():
        assert entered.wait(5)
        try:
            with transaction():
                identity = ensure_identity(db).identity
                db.set_setting('culvert_enabled', 'true', is_default=False)
            return identity
        finally:
            enabled.set()
            db.get_connection().close()

    monkeypatch.setattr(db, 'settings_transaction', gated_transaction)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(enable_concurrently)
        response = put(client, '/server-url', {'serverUrl': 'https://relay.example.com'})
        identity = future.result(timeout=5)
    assert response.status_code == 409
    assert response.get_json()['code'] == 'reset_required'
    assert ident(db).identity == identity
    assert db.get_setting('culvert_server_url') in (None, 'https://culvert.minuspod.app')
