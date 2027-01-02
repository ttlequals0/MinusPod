"""The client blueprint: token auth, pairing claim, devices, capabilities, and isolation from the admin API."""
import re

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import profile_by_username
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('client_api_test_', secret_key='client-api-test-secret')

import database
from api import limiter
from client_api.auth import EXEMPT_ENDPOINTS
from client_api.contract import CONTRACT_VERSION
from database.auth_lockout import LOCKOUT_THRESHOLD
from database.device_tokens import DeviceTokenError
from main_app import app

PW = 'correct-password-123456'
PUBLIC_IP = '8.8.4.4'
BASE = '/api/v1/client'
EXPIRED = '2000-01-01T00:00:00Z'


@pytest.fixture(params=['password', 'open'])
def db(request):
    d = database.Database()
    conn = d.get_connection()
    conn.execute("DELETE FROM device_tokens")
    conn.execute("DELETE FROM pairing_codes")
    conn.execute("DELETE FROM auth_failures")
    conn.execute("DELETE FROM api_tokens")
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt') if request.param == 'password' else '')
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    d.set_setting('app_password', '')
    d.set_setting('client_max_devices_per_profile', '25', is_default=False)
    conn.execute("DELETE FROM device_tokens")
    conn.execute("DELETE FROM pairing_codes")
    conn.execute("DELETE FROM auth_failures")
    conn.execute("DELETE FROM api_tokens")
    conn.commit()


@pytest.fixture
def owner(db):
    return profile_by_username(db, 'owner')


@pytest.fixture
def anon(db):
    return app.test_client()


def _bearer(token):
    return {'Authorization': f'Bearer {token}'}


def _body(code, **over):
    body = {'username': 'owner', 'pin': code['pin'], 'deviceId': 'phone-1', 'deviceName': 'Pixel 9',
            'appId': 'app.example.player'}
    body.update(over)
    return body


def _claim(client, code, **over):
    return client.post(f'{BASE}/pair/claim', json=_body(code, **over))


def _pair(db, client, profile_id, device_id):
    """Pair a device through the claim route; returns its token."""
    code = db.create_pairing_code(profile_id)
    resp = _claim(client, code, username=db.get_profile(profile_id)['username'], deviceId=device_id,
                  deviceName=f'Name {device_id}')
    assert resp.status_code == 201, resp.get_data(as_text=True)
    return resp.get_json()['deviceToken']


# ---- authentication ----

def test_a_client_route_without_a_token_is_401(anon):
    resp = anon.get(f'{BASE}/me')
    assert resp.status_code == 401
    assert resp.get_json()['code'] == 'invalid_token'


@pytest.mark.parametrize('value', ['Bearer', 'Bearer ', 'Basic dXNlcjpwdw==', 'Bearer some.proxy.jwt',
                                   'Bearer mpd_short', 'Bearer mpd_' + '!' * 43])
def test_other_values_are_401(anon, value):
    assert anon.get(f'{BASE}/me', headers={'Authorization': value}).status_code == 401


def test_an_unknown_device_token_is_401(anon):
    assert anon.get(f'{BASE}/me', headers=_bearer('mpd_' + 'x' * 43)).status_code == 401


def test_a_value_without_the_device_prefix_never_reaches_the_token_lookup(anon, db, monkeypatch):
    def fail(token):
        raise AssertionError('looked up')
    monkeypatch.setattr(type(db), 'verify_device_token', fail)
    assert anon.get(f'{BASE}/me', headers=_bearer('mp_' + 'x' * 43)).status_code == 401
    assert anon.get(f'{BASE}/me', headers=_bearer('x' * 46)).status_code == 401


def test_an_api_token_is_rejected_on_the_client_path(db, anon):
    token = 'mp_' + 'x' * 43
    if db.get_setting('app_password'):
        session = app.test_client()
        assert session.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
        csrf = session.get_cookie('minuspod_csrf').value
        token = session.post('/api/v1/auth/tokens', json={'name': 'k'}, headers={'X-CSRF-Token': csrf}).get_json()['token']
        assert session.get('/api/v1/feeds', headers=_bearer(token)).status_code == 200
    assert anon.get(f'{BASE}/me', headers=_bearer(token)).status_code == 401


def test_a_device_token_is_rejected_on_the_admin_api(db, owner, anon):
    token = _pair(db, anon, owner['id'], 'phone-1')
    assert anon.get(f'{BASE}/me', headers=_bearer(token)).status_code == 200
    assert anon.get('/api/v1/feeds', headers=_bearer(token)).status_code == 401
    assert anon.get('/api/v1/feeds', headers=_bearer('mpd_' + 'x' * 43)).status_code == 401


def test_a_device_token_does_not_ride_on_an_admin_session(db, owner):
    if not db.get_setting('app_password'):
        pytest.skip('needs a password to sign in')
    session = app.test_client()
    assert session.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    assert session.get('/api/v1/feeds').status_code == 200
    assert session.get('/api/v1/feeds', headers=_bearer('mpd_' + 'x' * 43)).status_code == 401


def test_a_client_response_sets_no_cookie_and_a_session_cookie_is_not_read(db, owner):
    session = app.test_client()
    if db.get_setting('app_password'):
        assert session.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    resp = session.get(f'{BASE}/me')
    assert resp.status_code == 401
    assert resp.headers.getlist('Set-Cookie') == []
    token = _pair(db, session, owner['id'], 'phone-1')
    for path in ('/me', '/ping', '/me/devices', '/capabilities'):
        resp = session.get(BASE + path, headers=_bearer(token))
        assert resp.status_code == 200
        assert resp.headers.getlist('Set-Cookie') == [], path
        assert 'Cookie' not in resp.headers.get('Vary', ''), path


def test_every_client_rule_but_ping_and_claim_needs_a_token(anon):
    assert EXEMPT_ENDPOINTS == {'client.ping', 'client.pair_claim'}
    checked = set()
    for rule in app.url_map.iter_rules():
        if not rule.endpoint.startswith('client.'):
            continue
        assert rule.rule.startswith(BASE + '/')
        if rule.endpoint in EXEMPT_ENDPOINTS:
            continue
        url = re.sub(r'<[^>]+>', 'x', re.sub(r'<int:[^>]+>', '1', rule.rule))
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            resp = anon.open(url, method=method)
            assert resp.status_code == 401, f'{method} {rule.rule}'
            checked.add(rule.endpoint)
    assert {'client.me', 'client.capabilities', 'client.start_pairing', 'client.remove_my_device'} <= checked


def test_failed_bearer_attempts_count_under_the_bearer_lockout_and_a_429_does_not(db, owner, anon):
    environ = {'REMOTE_ADDR': PUBLIC_IP}
    for value in ['mpd_' + 'x' * 43, 'mp_' + 'x' * 43, 'x' * 20] * 3:
        if db.check_lockout(f'bearer:{PUBLIC_IP}'):
            break
        assert anon.get(f'{BASE}/me', headers=_bearer(value), environ_base=environ).status_code == 401
    token = _pair(db, anon, owner['id'], 'phone-1')
    locked = anon.get(f'{BASE}/me', headers=_bearer(token), environ_base=environ)
    assert locked.status_code == 429
    assert locked.headers['Retry-After'].isdigit()
    assert locked.get_json()['retryAfterSeconds'] >= 1
    row = db.get_connection().execute(
        "SELECT failed_count FROM auth_failures WHERE ip = ?", (f'bearer:{PUBLIC_IP}',)).fetchone()
    anon.get(f'{BASE}/me', headers=_bearer('junk'), environ_base=environ)
    assert db.get_connection().execute(
        "SELECT failed_count FROM auth_failures WHERE ip = ?", (f'bearer:{PUBLIC_IP}',)).fetchone()[0] == row[0]
    assert row[0] == LOCKOUT_THRESHOLD
    assert anon.get(f'{BASE}/ping', environ_base=environ).status_code == 200


def test_private_addresses_are_never_locked_out(db, owner, anon):
    for _ in range(LOCKOUT_THRESHOLD + 2):
        assert anon.get(f'{BASE}/me', headers=_bearer('junk'), environ_base={'REMOTE_ADDR': '192.168.1.10'}).status_code == 401
    token = _pair(db, anon, owner['id'], 'phone-1')
    assert anon.get(f'{BASE}/me', headers=_bearer(token), environ_base={'REMOTE_ADDR': '192.168.1.10'}).status_code == 200


# ---- ping ----

def test_ping_needs_no_token_and_returns_exactly_three_fields(anon):
    resp = anon.get(f'{BASE}/ping')
    assert_response_conforms('get', '/client/ping', resp)
    body = resp.get_json()
    assert set(body) == {'serverId', 'contractVersion', 'pairingAvailable'}
    assert body['contractVersion'] == CONTRACT_VERSION and body['pairingAvailable'] is True
    assert anon.get(f'{BASE}/ping', headers=_bearer('junk')).status_code == 200


# ---- claim ----

def test_claim_by_username_and_pin_returns_a_token_and_a_second_claim_fails(db, owner, anon):
    code = db.create_pairing_code(owner['id'])
    resp = _claim(anon, code)
    assert_response_conforms('post', '/client/pair/claim', resp, 201)
    assert resp.headers['Cache-Control'] == 'no-store'
    body = resp.get_json()
    assert re.fullmatch(r'mpd_[A-Za-z0-9_-]{43}', body['deviceToken'])
    assert re.fullmatch(r'[0-9a-f]{16}\.[0-9a-f]{64}', body['feedKey'])
    assert body['profile']['username'] == 'owner' and body['device']['deviceId'] == 'phone-1'
    assert body['device']['pairedBy'] == {'source': 'web_ui', 'deviceId': None, 'deviceName': None}
    assert body['server']['name'] == 'MinusPod' and len(body['addresses']) == 1
    assert anon.get(f'{BASE}/me', headers=_bearer(body['deviceToken'])).status_code == 200
    second = _claim(anon, code, deviceId='phone-2')
    assert second.status_code == 403 and second.get_json()['code'] == 'pairing_failed'


def test_claim_by_qr_token(db, owner, anon):
    code = db.create_pairing_code(owner['id'])
    body = {'qrToken': code['qr_token'], 'deviceId': 'tablet', 'deviceName': 'Tablet', 'appId': 'app.example.player'}
    resp = anon.post(f'{BASE}/pair/claim', json=body)
    assert resp.status_code == 201 and resp.get_json()['profile']['username'] == 'owner'
    again = anon.post(f'{BASE}/pair/claim', json=body)
    assert again.status_code == 403 and again.get_json()['code'] == 'pairing_failed'
    unknown = anon.post(f'{BASE}/pair/claim', json={**body, 'qrToken': 'q' * 43})
    assert unknown.status_code == 403 and unknown.get_json()['code'] == 'pairing_failed'


def test_an_unknown_username_and_an_incorrect_pin_look_the_same(db, owner, anon):
    code = db.create_pairing_code(owner['id'])
    unknown = _claim(anon, code, username='nobody1')
    bad_pin = _claim(anon, code, pin='000000' if code['pin'] != '000000' else '000001')
    assert (unknown.status_code, unknown.get_json()) == (bad_pin.status_code, bad_pin.get_json())
    assert unknown.status_code == 403 and unknown.get_json()['code'] == 'pairing_failed'


@pytest.mark.parametrize('correct_pin', [True, False])
def test_expired_and_void_codes_name_themselves(db, owner, anon, correct_pin):
    code = db.create_pairing_code(owner['id'])
    pin = code['pin'] if correct_pin else ('000000' if code['pin'] != '000000' else '000001')
    db.get_connection().execute("UPDATE pairing_codes SET expires_at = ?", (EXPIRED,))
    db.get_connection().commit()
    resp = _claim(anon, code, pin=pin)
    assert resp.status_code == 403 and resp.get_json()['code'] == 'code_expired'
    fresh = db.create_pairing_code(owner['id'])
    db.get_connection().execute("UPDATE pairing_codes SET voided_at = ? WHERE voided_at IS NULL", (EXPIRED,))
    db.get_connection().commit()
    pin = fresh['pin'] if correct_pin else ('000000' if fresh['pin'] != '000000' else '000001')
    resp = _claim(anon, fresh, pin=pin)
    assert resp.status_code == 403 and resp.get_json()['code'] == 'code_void'


def test_a_qr_token_of_a_replaced_code_is_void(db, owner, anon):
    old = db.create_pairing_code(owner['id'])
    db.create_pairing_code(owner['id'])
    resp = anon.post(f'{BASE}/pair/claim', json={
        'qrToken': old['qr_token'], 'deviceId': 'x1', 'deviceName': 'X', 'appId': 'app.example'})
    assert resp.status_code == 403 and resp.get_json()['code'] == 'code_void'


def test_the_fifth_incorrect_pin_voids_the_code_from_a_private_address(db, owner, anon):
    code = db.create_pairing_code(owner['id'])
    wrong = '000000' if code['pin'] != '000000' else '000001'
    for _ in range(5):
        assert _claim(anon, code, pin=wrong).get_json()['code'] == 'pairing_failed'
    resp = _claim(anon, code)
    assert resp.status_code == 403 and resp.get_json()['code'] == 'code_void'


@pytest.mark.parametrize('change', [
    {'pin': '12345'}, {'pin': 123456}, {'username': 'abc'}, {'deviceId': ''}, {'deviceName': 'x' * 65},
    {'appId': None}, {'qrToken': 'q' * 43}, {'appVersion': 'v' * 33},
])
def test_a_malformed_claim_is_400(db, owner, anon, change):
    code = db.create_pairing_code(owner['id'])
    resp = _claim(anon, code, **change)
    assert resp.status_code == 400
    assert anon.post(f'{BASE}/pair/claim', data='nope').status_code == 400


@pytest.mark.parametrize('device_id', ['550e8400-e29b-41d4-a716-446655440000', 'pixel-9.main_2', 'a' * 64])
def test_a_url_safe_device_id_is_accepted(db, owner, anon, device_id):
    assert _claim(anon, db.create_pairing_code(owner['id']), deviceId=device_id).status_code == 201


@pytest.mark.parametrize('device_id', ['', 'a' * 65, 'a/b', 'a b', 'a?b', 'a#b', 'a%2Fb', '.hidden', '-x', '\u00e9clair'])
def test_an_unsafe_device_id_is_400_and_leaves_the_code_claimable(db, owner, anon, device_id):
    code = db.create_pairing_code(owner['id'])
    assert _claim(anon, code, deviceId=device_id).status_code == 400
    assert db.get_connection().execute("SELECT COUNT(*) FROM auth_failures").fetchone()[0] == 0
    assert _claim(anon, code).status_code == 201


def test_a_device_id_with_a_period_and_hyphen_is_removable_by_the_device_and_the_admin(db, owner, anon):
    token = _pair(db, anon, owner['id'], 'pixel-9.main')
    other = _pair(db, anon, owner['id'], 'tab-2.b')
    assert anon.delete(f'{BASE}/me/devices/pixel-9.main', headers=_bearer(other)).status_code == 200
    assert anon.get(f'{BASE}/me', headers=_bearer(token)).status_code == 401
    admin = app.test_client()
    if db.get_setting('app_password'):
        assert admin.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
        admin.csrf = {'X-CSRF-Token': admin.get_cookie('minuspod_csrf').value}
    else:
        admin.csrf = {}
    assert admin.delete(f'/api/v1/profiles/{owner["id"]}/devices/tab-2.b', headers=admin.csrf).status_code == 200
    assert anon.get(f'{BASE}/me', headers=_bearer(other)).status_code == 401


def test_a_device_that_claims_again_has_one_active_token(db, owner, anon):
    first = _pair(db, anon, owner['id'], 'phone-1')
    second = _pair(db, anon, owner['id'], 'phone-1')
    assert anon.get(f'{BASE}/me', headers=_bearer(first)).status_code == 401
    assert anon.get(f'{BASE}/me', headers=_bearer(second)).status_code == 200
    assert len(db.list_devices(owner['id'])) == 1


def test_a_full_profile_gets_409_limit_reached(db, owner, anon):
    db.set_setting('client_max_devices_per_profile', '1', is_default=False)
    _pair(db, anon, owner['id'], 'phone-1')
    code = db.create_pairing_code(owner['id'])
    resp = _claim(anon, code, deviceId='phone-2')
    assert resp.status_code == 409 and resp.get_json()['code'] == 'limit_reached'
    assert _claim(anon, db.create_pairing_code(owner['id']), deviceId='phone-1').status_code == 201


def test_a_claim_refused_for_the_device_limit_keeps_the_code_live(db, owner, anon):
    db.set_setting('client_max_devices_per_profile', '1', is_default=False)
    _pair(db, anon, owner['id'], 'phone-1')
    code = db.create_pairing_code(owner['id'])
    assert _claim(anon, code, deviceId='phone-2').status_code == 409
    row = db.get_connection().execute("SELECT used_at, voided_at, failed_attempts FROM pairing_codes "
                                      "ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(row) == (None, None, 0)
    db.set_setting('client_max_devices_per_profile', '2', is_default=False)
    assert _claim(anon, code, deviceId='phone-2').status_code == 201


def test_the_app_version_is_stored_at_claim_and_returned(db, owner, anon):
    code = db.create_pairing_code(owner['id'])
    resp = _claim(anon, code, appVersion='1.4.2')
    assert resp.status_code == 201 and resp.get_json()['device']['appVersion'] == '1.4.2'
    token = resp.get_json()['deviceToken']
    assert anon.get(f'{BASE}/me', headers=_bearer(token)).get_json()['device']['appVersion'] == '1.4.2'
    assert db.list_devices(owner['id'])[0]['app_version'] == '1.4.2'
    other = _claim(anon, db.create_pairing_code(owner['id']), deviceId='phone-2')
    assert other.get_json()['device']['appVersion'] is None


def test_a_code_whose_creating_device_was_removed_is_void(db, owner, anon):
    token = _pair(db, anon, owner['id'], 'phone-1')
    code = anon.post(f'{BASE}/me/pairing', headers=_bearer(token)).get_json()
    db.revoke_all_devices(owner['id'])
    db.get_connection().execute("UPDATE pairing_codes SET voided_at = NULL")
    db.get_connection().commit()
    resp = anon.post(f'{BASE}/pair/claim', json={
        'qrToken': code['qrPayload']['qrToken'], 'deviceId': 'x1', 'deviceName': 'X', 'appId': 'app.example'})
    assert resp.status_code == 403 and resp.get_json()['code'] == 'code_void'
    assert db.list_devices(owner['id']) == []


def test_a_web_created_code_does_not_depend_on_any_device(db, owner, anon):
    code = db.create_pairing_code(owner['id'])
    assert _claim(anon, code).status_code == 201


def test_a_removed_device_cannot_create_a_code(db, owner, anon):
    token = _pair(db, anon, owner['id'], 'phone-1')
    with pytest.raises(DeviceTokenError):
        db.create_pairing_code(owner['id'], created_by_device_id='unknown-device')
    db.revoke_all_devices(owner['id'])
    assert anon.post(f'{BASE}/me/pairing', headers=_bearer(token)).status_code == 401


def test_the_address_list_is_the_setting_when_set(db, owner, anon):
    db.set_setting('client_addresses', '["https://minuspod.example.net:8020","http://192.168.1.5:8000"]', is_default=False)
    try:
        token = _pair(db, anon, owner['id'], 'phone-1')
        body = anon.get(f'{BASE}/me', headers=_bearer(token)).get_json()
        assert body['addresses'] == ['https://minuspod.example.net:8020', 'http://192.168.1.5:8000']
    finally:
        db.set_setting('client_addresses', '[]', is_default=False)


def test_the_claim_rate_limit_is_429_with_retry_after_and_is_not_counted_toward_the_lockout(db, anon):
    limiter.enabled = True
    limiter.reset()
    environ = {'REMOTE_ADDR': PUBLIC_IP}
    try:
        statuses = [anon.post(f'{BASE}/pair/claim', json={}, environ_base=environ).status_code for _ in range(11)]
        assert statuses[:10] == [400] * 10 and statuses[10] == 429
        limited = anon.post(f'{BASE}/pair/claim', json={}, environ_base=environ)
        assert limited.status_code == 429 and limited.headers['Retry-After'].isdigit()
        assert limited.get_json()['retryAfterSeconds'] >= 1
        assert db.get_connection().execute("SELECT COUNT(*) FROM auth_failures").fetchone()[0] == 0
    finally:
        limiter.reset()
        limiter.enabled = False


@pytest.mark.parametrize('path', ['/ping', '/me', '/capabilities'])
def test_a_client_route_in_no_rate_group_is_limited_by_the_server_wide_per_ip_default(db, owner, anon, path):
    # No client rate group covers these routes: only the default of 200 per minute per IP (per route) applies.
    token = _pair(db, anon, owner['id'], 'phone-1')
    limiter.enabled = True
    limiter.reset()
    environ = {'REMOTE_ADDR': PUBLIC_IP}
    try:
        statuses = [anon.get(f'{BASE}{path}', headers=_bearer(token), environ_base=environ).status_code
                    for _ in range(201)]
        assert statuses[:200] == [200] * 200 and statuses[200] == 429
        other_ip = anon.get(f'{BASE}{path}', headers=_bearer(token), environ_base={'REMOTE_ADDR': '8.8.8.8'})
        assert other_ip.status_code == 200
    finally:
        limiter.reset()
        limiter.enabled = False


# ---- me, devices, pairing ----

def test_me_and_the_device_list(db, owner, anon):
    token = _pair(db, anon, owner['id'], 'phone-1')
    other = _pair(db, anon, owner['id'], 'tablet-1')
    me = anon.get(f'{BASE}/me', headers=_bearer(token))
    assert_response_conforms('get', '/client/me', me)
    assert me.get_json()['device']['deviceId'] == 'phone-1' and me.get_json()['device']['current'] is True
    listing = anon.get(f'{BASE}/me/devices', headers=_bearer(other))
    assert_response_conforms('get', '/client/me/devices', listing)
    assert {d['deviceId']: d['current'] for d in listing.get_json()['devices']} == {'phone-1': False, 'tablet-1': True}


def test_removing_a_device_revokes_its_token_and_keeps_the_profile(db, owner, anon):
    keep = _pair(db, anon, owner['id'], 'phone-1')
    gone = _pair(db, anon, owner['id'], 'tablet-1')
    resp = anon.delete(f'{BASE}/me/devices/tablet-1', headers=_bearer(keep))
    assert resp.status_code == 200 and resp.get_json() == {'removed': 1, 'pairedDevices': []}
    assert anon.get(f'{BASE}/me', headers=_bearer(gone)).status_code == 401
    assert anon.get(f'{BASE}/me', headers=_bearer(keep)).status_code == 200
    assert db.get_profile(owner['id']) == owner
    assert anon.delete(f'{BASE}/me/devices/tablet-1', headers=_bearer(keep)).status_code == 404
    assert anon.delete(f'{BASE}/me/devices/x', headers=_bearer(keep)).status_code == 404


def test_a_device_can_remove_itself(db, owner, anon):
    token = _pair(db, anon, owner['id'], 'phone-1')
    assert anon.delete(f'{BASE}/me/devices/phone-1', headers=_bearer(token)).status_code == 200
    assert anon.get(f'{BASE}/me', headers=_bearer(token)).status_code == 401
    assert db.get_profile(owner['id']) == owner


def test_a_device_cannot_remove_another_profiles_device(db, owner, anon):
    other = db.create_profile('listener1', 'Listener')
    mine = _pair(db, anon, owner['id'], 'phone-1')
    theirs = _pair(db, anon, other['id'], 'phone-1')
    assert anon.delete(f'{BASE}/me/devices/phone-1', headers=_bearer(mine)).status_code == 200
    assert anon.get(f'{BASE}/me', headers=_bearer(theirs)).status_code == 200


def test_pairing_from_a_device_records_who_paired_and_with_paired_removes_the_chain(db, owner, anon):
    a = _pair(db, anon, owner['id'], 'phone-1')
    b = _pair(db, anon, owner['id'], 'tablet-1')
    resp = anon.post(f'{BASE}/me/pairing', headers=_bearer(a))
    assert_response_conforms('post', '/client/me/pairing', resp, 201)
    assert resp.headers['Cache-Control'] == 'no-store'
    code = resp.get_json()
    assert code['username'] == 'owner' and 'pin' in code
    assert code['qrPayload']['v'] == 1 and len(code['qrPayload']['qrToken']) == 43
    assert code['pin'] not in str(code['qrPayload']) and code['qrPayload']['serverId']
    claimed = anon.post(f'{BASE}/pair/claim', json={
        'qrToken': code['qrPayload']['qrToken'], 'deviceId': 'watch-1', 'deviceName': 'Watch', 'appId': 'app.example'})
    assert claimed.status_code == 201
    assert claimed.get_json()['device']['pairedBy'] == {
        'source': 'device', 'deviceId': 'phone-1', 'deviceName': 'Name phone-1'}
    watch = claimed.get_json()['deviceToken']
    without = anon.delete(f'{BASE}/me/devices/phone-1', headers=_bearer(b))
    assert without.status_code == 200 and without.get_json()['removed'] == 1
    assert [d['deviceId'] for d in without.get_json()['pairedDevices']] == ['watch-1']
    assert without.get_json()['pairedDevices'][0]['pairedBy'] == {
        'source': 'device', 'deviceId': 'phone-1', 'deviceName': 'Name phone-1'}
    code = anon.post(f'{BASE}/me/pairing', headers=_bearer(b)).get_json()
    relay = anon.post(f'{BASE}/pair/claim', json={
        'qrToken': code['qrPayload']['qrToken'], 'deviceId': 'relay-1', 'deviceName': 'Relay', 'appId': 'app.example'}).get_json()['deviceToken']
    code = anon.post(f'{BASE}/me/pairing', headers=_bearer(relay)).get_json()
    anon.post(f'{BASE}/pair/claim', json={
        'qrToken': code['qrPayload']['qrToken'], 'deviceId': 'leaf-1', 'deviceName': 'Leaf', 'appId': 'app.example'})
    via_relay = anon.delete(f'{BASE}/me/devices/tablet-1', headers=_bearer(relay))
    assert [d['deviceId'] for d in via_relay.get_json()['pairedDevices']] == ['relay-1', 'leaf-1']
    b = relay
    assert anon.get(f'{BASE}/me', headers=_bearer(watch)).status_code == 200
    assert anon.get(f'{BASE}/me', headers=_bearer(a)).status_code == 401

    c = _pair(db, anon, owner['id'], 'phone-2')
    code = anon.post(f'{BASE}/me/pairing', headers=_bearer(c)).get_json()
    token = anon.post(f'{BASE}/pair/claim', json={
        'qrToken': code['qrPayload']['qrToken'], 'deviceId': 'watch-2', 'deviceName': 'Watch 2',
        'appId': 'app.example'}).get_json()['deviceToken']
    both = anon.delete(f'{BASE}/me/devices/phone-2?withPaired=true', headers=_bearer(b))
    assert both.get_json() == {'removed': 2, 'pairedDevices': []}
    assert anon.get(f'{BASE}/me', headers=_bearer(token)).status_code == 401
    assert anon.delete(f'{BASE}/me/devices/phone-2?withPaired=maybe', headers=_bearer(b)).status_code == 400


def test_a_new_code_from_a_device_voids_the_previous_one(db, owner, anon):
    token = _pair(db, anon, owner['id'], 'phone-1')
    first = anon.post(f'{BASE}/me/pairing', headers=_bearer(token)).get_json()
    anon.post(f'{BASE}/me/pairing', headers=_bearer(token))
    resp = anon.post(f'{BASE}/pair/claim', json={
        'qrToken': first['qrPayload']['qrToken'], 'deviceId': 'x1', 'deviceName': 'X', 'appId': 'app.example'})
    assert resp.status_code == 403 and resp.get_json()['code'] == 'code_void'


# ---- capabilities ----

def test_capabilities_match_the_contract(db, owner, anon):
    token = _pair(db, anon, owner['id'], 'phone-1')
    resp = anon.get(f'{BASE}/capabilities', headers=_bearer(token))
    assert_response_conforms('get', '/client/capabilities', resp)
    body = resp.get_json()
    from utils.app_version import APP_VERSION
    assert body['serverVersion'] == APP_VERSION
    assert body['contractVersion'] == CONTRACT_VERSION and body['stable'] is False
    assert set(body['limits']) == {
        'syncItemsPerRequest', 'devicesPerProfile', 'sessionsPerProfile', 'sessionArchiveBytesPerProfile', 'itemsPerProfile', 'itemBytesPerProfile',
        'statisticsRowsPerProfile', 'eventRetentionDays', 'latestPerRequest', 'requestsPerDay', 'newFeedsPerDay'}
    assert body['limits']['syncItemsPerRequest'] == 500 and body['limits']['devicesPerProfile'] == 25
    features = body['features']
    assert features['poke'] == [] and features['feedbackMode'] == 'review'
    assert {name for name, v in features.items() if v is True} == {'directFeeds', 'deviceCanAddProcessedShow', 'sessions'}
    db.set_setting('client_max_devices_per_profile', '7', is_default=False)
    assert anon.get(f'{BASE}/capabilities', headers=_bearer(token)).get_json()['limits']['devicesPerProfile'] == 7
