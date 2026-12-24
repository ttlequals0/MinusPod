"""Mac app pairing routes: launcher-guarded token minting, token-authorized feed list, page and address."""
from datetime import datetime, timedelta, timezone

import pytest

from tests.app_bootstrap import bootstrap
from tests.socket_helpers import FakeSocket

_test_data_dir = bootstrap('app_pairing_test_', secret_key='app-pairing-test-secret')

import base_url
import database
import pairing_tokens
import secrets_crypto
import culvert_status_store
from culvert_identity import IDENTITY_KEYS, ensure_identity, load_identity
from culvert_slug import slug_hash
from culvert_status import CulvertStatus
from culvert_urls import RemoteAddress
from utils.culvert_defaults import CULVERT_DEFAULT_SERVER_URL
from main_app import app, db as app_db
from tests.integration.openapi_conformance import assert_response_conforms
from werkzeug.security import generate_password_hash

SECRET = 'launcher-secret-for-tests'
HEADER = {'X-MinusPod-Launcher-Secret': SECRET}
CANONICAL = 'http://example-mac.local:8000'
KEY = 'd' * 64
SLUG = 'example-podcast'
T0 = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv('BASE_URL', raising=False)
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', CANONICAL)
    monkeypatch.setenv('MINUSPOD_APP_LOCAL_NAME', 'example-mac.local')
    monkeypatch.setenv('MINUSPOD_APP_LAUNCHER_SECRET', SECRET)
    monkeypatch.setattr(pairing_tokens, 'utc_now', lambda: T0)
    base_url._warned_app_values.clear()
    prev = database.Database._instance
    database.Database._instance = app_db
    app_db.set_setting('base_url', '')
    app_db.clear_setting(pairing_tokens.PAIRING_SETTING)
    if not app_db.get_podcast_by_slug(SLUG):
        app_db.create_podcast(SLUG, 'https://up.example.com/a.xml', 'Example Podcast')
    yield
    # A leftover feed would make later files' requests for this slug refresh it over the network.
    app_db.delete_podcast(SLUG)
    app_db.clear_setting(pairing_tokens.PAIRING_SETTING)
    app_db.set_setting('feed_auth_enabled', 'false', is_default=False)
    app_db.set_setting('feed_auth_key', '', is_default=False)
    app_db.set_setting('app_password', '')
    database.Database._instance = prev


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _feed_auth(on):
    app_db.set_setting('feed_auth_enabled', 'true' if on else 'false', is_default=False)
    app_db.set_setting('feed_auth_key', KEY if on else '', is_default=False)


def _mint(client):
    resp = client.post('/api/v1/app/pairing', headers=HEADER)
    assert resp.status_code == 201
    return resp.get_json()


def test_create_returns_token_expiry_and_path(client):
    body = _mint(client)
    assert body['path'] == f"/pair/{body['token']}"
    assert body['expiresAt'] == '2026-12-19T12:10:00Z'
    assert len(body['token']) >= 43
    assert body['token'] not in app_db.get_setting(pairing_tokens.PAIRING_SETTING)


def test_create_refuses_a_non_loopback_peer(client):
    resp = client.post('/api/v1/app/pairing', headers=HEADER, environ_overrides={'REMOTE_ADDR': '192.0.2.50'})
    assert resp.status_code == 403


def test_create_refuses_a_forwarded_loopback_claim(client):
    headers = {**HEADER, 'X-Forwarded-For': '127.0.0.1'}
    resp = client.post('/api/v1/app/pairing', headers=headers, environ_overrides={'REMOTE_ADDR': '192.0.2.50'})
    assert resp.status_code == 403


@pytest.mark.parametrize('headers', [{}, {'X-MinusPod-Launcher-Secret': 'wrong'}, {'X-MinusPod-Launcher-Secret': ''}])
def test_create_refuses_a_missing_or_wrong_secret(client, headers):
    assert client.post('/api/v1/app/pairing', headers=headers).status_code == 403


@pytest.mark.parametrize('value', [None, '', '   '])
def test_every_route_is_404_without_the_launcher_secret(client, monkeypatch, value):
    token = _mint(client)['token']
    if value is None:
        monkeypatch.delenv('MINUSPOD_APP_LAUNCHER_SECRET')
    else:
        monkeypatch.setenv('MINUSPOD_APP_LAUNCHER_SECRET', value)
    assert client.post('/api/v1/app/pairing', headers=HEADER).status_code == 404
    assert client.get('/api/v1/app/pairing', headers=HEADER).status_code == 404
    assert client.get(f'/api/v1/app/pairing/{token}').status_code == 404
    assert client.post(f'/api/v1/app/pairing/{token}/address', json={'address': 'ip'}).status_code == 404
    page = client.get(f'/pair/{token}')
    assert page.status_code == 404
    assert 'Add MinusPod feeds' not in page.get_data(as_text=True)
    assert client.get('/pair-assets/pair.js').status_code == 404


def test_state_route_has_the_same_guard(client):
    assert client.get('/api/v1/app/pairing').status_code == 403
    assert client.get('/api/v1/app/pairing', headers=HEADER,
                      environ_overrides={'REMOTE_ADDR': '192.0.2.50'}).status_code == 403
    assert client.get('/api/v1/app/pairing', headers=HEADER).get_json() == {'ipPaired': False}



def test_unknown_token_is_404_everywhere(client):
    token = 'a' * 43
    assert client.get(f'/api/v1/app/pairing/{token}').status_code == 404
    assert client.post(f'/api/v1/app/pairing/{token}/address', json={'address': 'ip'}).status_code == 404
    assert client.get(f'/pair/{token}').status_code == 404
    assert client.get('/pair/short').status_code == 404


def test_live_token_conditional_request_stays_304(client):
    token = _mint(client)['token']
    etag = client.get(f'/pair/{token}').headers['ETag']
    assert client.get(f'/pair/{token}', headers={'If-None-Match': etag}).status_code == 304


def test_expired_token_is_404_everywhere(client, monkeypatch):
    token = _mint(client)['token']
    assert client.get(f'/pair/{token}').status_code == 200
    monkeypatch.setattr(pairing_tokens, 'utc_now', lambda: T0 + timedelta(minutes=10, seconds=1))
    assert client.get(f'/api/v1/app/pairing/{token}').status_code == 404
    assert client.post(f'/api/v1/app/pairing/{token}/address', json={'address': 'ip'}).status_code == 404
    expired_page = client.get(f'/pair/{token}')
    assert expired_page.status_code == 404
    assert expired_page.mimetype == 'text/html'
    assert expired_page.headers['Cache-Control'] == 'no-store'
    assert expired_page.headers['Referrer-Policy'] == 'no-referrer'
    assert 'Set-Cookie' not in expired_page.headers
    assert 'Add MinusPod feeds' in expired_page.get_data(as_text=True)



def test_feed_list_with_feed_auth_on(client):
    _feed_auth(True)
    token = _mint(client)['token']
    resp = client.get(f'/api/v1/app/pairing/{token}', headers={'Host': '192.0.2.10:8000'},
                      environ_overrides={'gunicorn.socket': FakeSocket(('192.0.2.10', 8000))})
    body = resp.get_json()
    assert resp.status_code == 200
    assert resp.headers['Cache-Control'] == 'no-store'
    assert resp.headers['Referrer-Policy'] == 'no-referrer'
    assert body['ipBase'] == 'http://192.0.2.10:8000'
    assert body['nameBase'] == CANONICAL
    assert body['healthPath'] == '/api/v1/health'
    assert body['expiresAt'] == '2026-12-19T12:10:00Z'
    assert {'slug': SLUG, 'title': 'Example Podcast', 'path': f'/{SLUG}?key={KEY}'} in body['feeds']
    assert 'opmlPath' not in body


def test_feed_list_with_feed_auth_off(client):
    _feed_auth(False)
    token = _mint(client)['token']
    body = client.get(f'/api/v1/app/pairing/{token}').get_json()
    assert {'slug': SLUG, 'title': 'Example Podcast', 'path': f'/{SLUG}'} in body['feeds']
    assert 'opmlPath' not in body
    assert body['ipBase'] == CANONICAL


@pytest.fixture
def culvert(monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-app-pairing')
    secrets_crypto.reset_cache()
    yield
    for key in (*IDENTITY_KEYS, 'culvert_enabled'):
        app_db.clear_setting(key)
    secrets_crypto.reset_cache()


def _culvert_on(identity=True):
    if identity:
        ensure_identity(app_db)
    app_db.set_setting('culvert_enabled', 'true', is_default=False)


def _pairing_feeds(client):
    token = _mint(client)['token']
    return token, client.get(f'/api/v1/app/pairing/{token}').get_json()


def test_feed_list_hands_out_remote_addresses_while_culvert_is_usable(client, culvert):
    _feed_auth(True)
    _culvert_on()
    identity = load_identity(app_db).identity
    address = RemoteAddress(CULVERT_DEFAULT_SERVER_URL, identity.route_token, identity.slug_key)
    _, body = _pairing_feeds(client)
    assert body['ipBase'] == address.base and body['nameBase'] is None
    assert {'slug': SLUG, 'title': 'Example Podcast',
            'path': f'/{slug_hash(identity.slug_key, SLUG)}?key={KEY}'} in body['feeds']
    assert 'opmlPath' not in body


def test_feed_list_stays_local_while_culvert_is_off_or_unusable(client, culvert):
    _feed_auth(True)
    app_db.set_setting('culvert_enabled', 'false', is_default=False)
    ensure_identity(app_db)
    _, off = _pairing_feeds(client)
    assert off['nameBase'] == CANONICAL and {'slug': SLUG, 'title': 'Example Podcast', 'path': f'/{SLUG}?key={KEY}'} in off['feeds']
    for key in IDENTITY_KEYS:
        app_db.clear_setting(key)
    _culvert_on(identity=False)
    _, no_identity = _pairing_feeds(client)
    assert no_identity['nameBase'] == CANONICAL and no_identity['ipBase'] == CANONICAL
    assert {'slug': SLUG, 'title': 'Example Podcast', 'path': f'/{SLUG}?key={KEY}'} in no_identity['feeds']


def test_a_remote_address_choice_does_not_mark_the_phone_ip_paired(client, culvert):
    _culvert_on()
    token = _mint(client)['token']
    assert client.post(f'/api/v1/app/pairing/{token}/address', json={'address': 'ip'}).status_code == 204
    assert client.get('/api/v1/app/pairing', headers=HEADER).get_json() == {'ipPaired': False}


def test_loopback_request_never_yields_a_loopback_ip_base(client):
    token = _mint(client)['token']
    body = client.get(f'/api/v1/app/pairing/{token}', headers={'Host': '127.0.0.1:8000'}).get_json()
    assert body['ipBase'] == CANONICAL


def test_name_base_is_null_without_a_local_name(client, monkeypatch):
    token = _mint(client)['token']
    monkeypatch.delenv('MINUSPOD_APP_LOCAL_NAME')
    assert client.get(f'/api/v1/app/pairing/{token}').get_json()['nameBase'] is None


def test_name_base_keeps_the_url_prefix(client, monkeypatch):
    monkeypatch.setattr(base_url.config, 'URL_PREFIX', '/minuspod')
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', f'{CANONICAL}/minuspod')
    assert base_url.local_name_base_url() == f'{CANONICAL}/minuspod'


def test_json_routes_conform_to_the_spec(client):
    _feed_auth(True)
    body = _mint(client)
    token = body['token']
    assert_response_conforms('get', '/app/pairing', client.get('/api/v1/app/pairing', headers=HEADER))
    assert_response_conforms('get', '/app/pairing/{token}', client.get(f'/api/v1/app/pairing/{token}'))
    _feed_auth(False)
    assert_response_conforms('get', '/app/pairing/{token}', client.get(f'/api/v1/app/pairing/{token}'))



def test_address_ip_sets_the_flag_and_name_keeps_it(client):
    token = _mint(client)['token']
    assert client.post(f'/api/v1/app/pairing/{token}/address', json={'address': 'name'}).status_code == 204
    assert client.get('/api/v1/app/pairing', headers=HEADER).get_json() == {'ipPaired': False}
    resp = client.post(f'/api/v1/app/pairing/{token}/address', json={'address': 'ip'})
    assert resp.status_code == 204 and resp.get_data() == b''
    assert client.get('/api/v1/app/pairing', headers=HEADER).get_json() == {'ipPaired': True}
    client.post(f'/api/v1/app/pairing/{token}/address', json={'address': 'name'})
    assert client.get('/api/v1/app/pairing', headers=HEADER).get_json() == {'ipPaired': True}


@pytest.mark.parametrize('payload', [{}, {'address': 'other'}, {'address': 5}, [], 'ip'])
def test_address_bad_body_is_400(client, payload):
    token = _mint(client)['token']
    assert client.post(f'/api/v1/app/pairing/{token}/address', json=payload).status_code == 400


def test_address_without_a_body_is_400(client):
    token = _mint(client)['token']
    assert client.post(f'/api/v1/app/pairing/{token}/address').status_code == 400



def test_page_is_served_for_a_live_token_with_private_headers(client):
    token = _mint(client)['token']
    resp = client.get(f'/pair/{token}')
    assert resp.status_code == 200
    assert resp.mimetype == 'text/html'
    assert resp.headers['Cache-Control'] == 'no-store'
    assert resp.headers['Referrer-Policy'] == 'no-referrer'
    csp = resp.headers['Content-Security-Policy']
    assert f'connect-src \'self\' {CANONICAL}' in csp
    assert "default-src 'none'" in csp and "img-src 'self';" in csp
    assert 'https:' not in csp and 'unsafe-inline' not in csp
    assert 'Add MinusPod feeds' in resp.get_data(as_text=True)


def test_page_assets_are_served_under_the_app(client):
    assert client.get('/pair-assets/pair.js').mimetype == 'text/javascript'
    assert client.get('/pair-assets/pair.css').mimetype == 'text/css'
    assert client.get('/pair-assets/other.js').status_code == 404


def test_page_ships_no_external_resources():
    from main_app.routes import PAIR_PAGE_DIR
    for name in ('index.html', 'pair.js', 'pair.css'):
        text = (PAIR_PAGE_DIR / name).read_text()
        assert 'https://' not in text and 'innerHTML' not in text



def test_routes_need_no_session_or_csrf_when_a_password_is_set(client):
    app_db.set_setting('app_password', generate_password_hash('pw-for-pairing-tests', method='scrypt'))
    assert client.get('/api/v1/feeds').status_code == 401
    token = _mint(client)['token']
    assert client.get(f'/api/v1/app/pairing/{token}').status_code == 200
    assert client.post(f'/api/v1/app/pairing/{token}/address', json={'address': 'ip'}).status_code == 204
    assert client.get(f'/pair/{token}').status_code == 200
    assert client.get('/api/v1/app/pairing', headers=HEADER).status_code == 200
    assert 'Set-Cookie' not in client.get(f'/pair/{token}').headers


def test_exempt_endpoints_are_real_routes():
    from api.auth_state import APP_PAIRING_ENDPOINTS
    assert APP_PAIRING_ENDPOINTS <= {rule.endpoint for rule in app.url_map.iter_rules()}


def _publish_contract(contract):
    status = CulvertStatus()
    status.connected(30, contract)
    culvert_status_store.StatusPublisher(app_db).publish(
        status.snapshot(), culvert_status_store.fingerprint(load_identity(app_db).identity))


def test_pairing_reports_add_page_only_for_a_remote_address_on_a_new_enough_relay(client, culvert):
    app_db.clear_setting(culvert_status_store.STATUS_SETTING)
    _, local = _pairing_feeds(client)
    assert local['addPage'] is False
    _culvert_on()
    for contract, expected in (('0.1.0', False), ('0.2.0', True), ('0.3.1', True), ('1.0.0', False), (None, False)):
        _publish_contract(contract)
        assert _pairing_feeds(client)[1]['addPage'] is expected
    app_db.set_setting('culvert_enabled', 'false', is_default=False)
    assert _pairing_feeds(client)[1]['addPage'] is False
    app_db.clear_setting(culvert_status_store.STATUS_SETTING)
