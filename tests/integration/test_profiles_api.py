"""Admin routes for profiles, their devices and pairing codes."""
import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import profile_by_username
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('profiles_api_test_', secret_key='profiles-api-test-secret')

import database
from api import limiter
from main_app import app

PW = 'correct-password-123456'
API = '/api/v1'


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    for table in ('device_tokens', 'pairing_codes', 'api_tokens', 'auth_failures'):
        conn.execute(f"DELETE FROM {table}")  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    d.set_setting('app_password', '')
    d.set_setting('client_max_profiles', '50', is_default=False)
    for table in ('device_tokens', 'pairing_codes', 'api_tokens'):
        conn.execute(f"DELETE FROM {table}")  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()


@pytest.fixture
def session(db):
    client = app.test_client()
    assert client.post(f'{API}/auth/login', json={'password': PW}).status_code == 200
    client.csrf = {'X-CSRF-Token': client.get_cookie('minuspod_csrf').value}
    return client


@pytest.fixture
def api_token(session):
    return session.post(f'{API}/auth/tokens', json={'name': 'automation'}, headers=session.csrf).get_json()['token']


@pytest.fixture
def owner(db):
    return profile_by_username(db, 'owner')


def _claim(client, code, username='owner', device_id='phone-1', **over):
    body = {'username': username, 'pin': code['pin'], 'deviceId': device_id, 'deviceName': f'Name {device_id}',
            'appId': 'app.example'}
    body.update(over)
    return client.post(f'{API}/client/pair/claim', json=body)


def _pair(db, profile_id, device_id, username='owner'):
    code = db.create_pairing_code(profile_id)
    resp = _claim(app.test_client(), code, username=username, device_id=device_id)
    assert resp.status_code == 201
    return resp.get_json()['deviceToken']


# ---- profiles ----

def test_list_and_create(session, owner):
    listing = session.get(f'{API}/profiles')
    assert_response_conforms('get', '/profiles', listing)
    assert [p['username'] for p in listing.get_json()['profiles']] == ['owner']
    assert listing.get_json()['profiles'][0]['deviceCount'] == 0
    resp = session.post(f'{API}/profiles', json={'username': 'Alice.Smith', 'displayName': 'Alice'}, headers=session.csrf)
    assert_response_conforms('post', '/profiles', resp, 201)
    assert resp.get_json()['username'] == 'alice.smith' and resp.get_json()['displayName'] == 'Alice'
    assert resp.get_json()['deviceCount'] == 0


@pytest.mark.parametrize('username', ['abcd', 'a' * 33, 'has space', 'UPPER!', '', None, 12345])
def test_username_rules(session, username):
    resp = session.post(f'{API}/profiles', json={'username': username}, headers=session.csrf)
    assert resp.status_code == 400 and resp.get_json()['code'] == 'invalid_username'


def test_a_duplicate_username_ignores_case(session):
    resp = session.post(f'{API}/profiles', json={'username': 'OWNER'}, headers=session.csrf)
    assert resp.status_code == 409 and resp.get_json()['code'] == 'username_taken'


def test_a_long_display_name_is_400(session):
    resp = session.post(f'{API}/profiles', json={'username': 'alice', 'displayName': 'x' * 65}, headers=session.csrf)
    assert resp.status_code == 400


def test_the_profile_limit_is_409(session, db):
    db.set_setting('client_max_profiles', '1', is_default=False)
    resp = session.post(f'{API}/profiles', json={'username': 'alice'}, headers=session.csrf)
    assert resp.status_code == 409 and resp.get_json()['code'] == 'profile_limit'


def test_rename(session, db, owner):
    resp = session.patch(f'{API}/profiles/{owner["id"]}', json={'username': 'household', 'displayName': 'Home'},
                         headers=session.csrf)
    assert_response_conforms('patch', '/profiles/{profileId}', resp)
    assert resp.get_json()['username'] == 'household' and resp.get_json()['displayName'] == 'Home'
    other = db.create_profile('alice', 'Alice')
    taken = session.patch(f'{API}/profiles/{other["id"]}', json={'username': 'Household'}, headers=session.csrf)
    assert taken.status_code == 409
    assert session.patch(f'{API}/profiles/{owner["id"]}', json={}, headers=session.csrf).status_code == 400
    assert session.patch(f'{API}/profiles/99999', json={'displayName': 'x'}, headers=session.csrf).status_code == 404
    db.update_profile(owner['id'], username='owner', display_name='Owner')


def test_delete_revokes_its_devices_and_the_last_profile_stays(session, db, owner):
    other = db.create_profile('alice', 'Alice')
    token = _pair(db, other['id'], 'phone-1', username='alice')
    assert session.delete(f'{API}/profiles/{other["id"]}', headers=session.csrf).status_code == 204
    assert app.test_client().get(f'{API}/client/me', headers={'Authorization': f'Bearer {token}'}).status_code == 401
    assert session.delete(f'{API}/profiles/{other["id"]}', headers=session.csrf).status_code == 404
    last = session.delete(f'{API}/profiles/{owner["id"]}', headers=session.csrf)
    assert last.status_code == 409 and last.get_json()['code'] == 'last_profile'


# ---- devices ----

def test_the_device_list_shows_how_each_device_was_paired(session, db, owner):
    a = _pair(db, owner['id'], 'phone-1')
    code = app.test_client().post(f'{API}/client/me/pairing', headers={'Authorization': f'Bearer {a}'}).get_json()
    claimed = app.test_client().post(f'{API}/client/pair/claim', json={
        'qrToken': code['qrPayload']['qrToken'], 'deviceId': 'watch-1', 'deviceName': 'Watch', 'appId': 'app.example'})
    assert claimed.status_code == 201
    resp = session.get(f'{API}/profiles/{owner["id"]}/devices')
    assert_response_conforms('get', '/profiles/{profileId}/devices', resp)
    by_id = {d['deviceId']: d for d in resp.get_json()['devices']}
    assert by_id['phone-1']['pairedBy'] == {'source': 'web_ui', 'deviceId': None, 'deviceName': None}
    assert by_id['watch-1']['pairedBy'] == {'source': 'device', 'deviceId': 'phone-1', 'deviceName': 'Name phone-1'}
    assert not any(d['current'] for d in by_id.values())
    assert session.get(f'{API}/profiles/99999/devices').status_code == 404
    listing = session.get(f'{API}/profiles').get_json()['profiles'][0]
    assert listing['deviceCount'] == 2


def test_remove_one_device_with_and_without_its_paired_devices(session, db, owner):
    a = _pair(db, owner['id'], 'phone-1')
    code = app.test_client().post(f'{API}/client/me/pairing', headers={'Authorization': f'Bearer {a}'}).get_json()
    watch = app.test_client().post(f'{API}/client/pair/claim', json={
        'qrToken': code['qrPayload']['qrToken'], 'deviceId': 'watch-1', 'deviceName': 'Watch',
        'appId': 'app.example'}).get_json()['deviceToken']
    base = f'{API}/profiles/{owner["id"]}/devices'
    alone = session.delete(f'{base}/phone-1', headers=session.csrf)
    assert_response_conforms('delete', '/profiles/{profileId}/devices/{deviceId}', alone)
    assert alone.get_json()['removed'] == 1
    assert [d['deviceId'] for d in alone.get_json()['pairedDevices']] == ['watch-1']
    assert alone.get_json()['pairedDevices'][0]['pairedBy'] == {
        'source': 'device', 'deviceId': 'phone-1', 'deviceName': 'Name phone-1'}
    assert app.test_client().get(f'{API}/client/me', headers={'Authorization': f'Bearer {watch}'}).status_code == 200
    assert session.delete(f'{base}/phone-1', headers=session.csrf).status_code == 404

    b = _pair(db, owner['id'], 'phone-2')
    code = app.test_client().post(f'{API}/client/me/pairing', headers={'Authorization': f'Bearer {b}'}).get_json()
    child = app.test_client().post(f'{API}/client/pair/claim', json={
        'qrToken': code['qrPayload']['qrToken'], 'deviceId': 'watch-2', 'deviceName': 'Watch 2',
        'appId': 'app.example'}).get_json()['deviceToken']
    both = session.delete(f'{base}/phone-2?withPaired=true', headers=session.csrf)
    assert both.get_json() == {'removed': 2, 'pairedDevices': []}
    assert app.test_client().get(f'{API}/client/me', headers={'Authorization': f'Bearer {child}'}).status_code == 401
    token = _pair(db, owner['id'], 'phone-3')
    for child in ('relay-1', 'leaf-1'):
        code = app.test_client().post(f'{API}/client/me/pairing', headers={'Authorization': f'Bearer {token}'}).get_json()
        token = app.test_client().post(f'{API}/client/pair/claim', json={
            'qrToken': code['qrPayload']['qrToken'], 'deviceId': child, 'deviceName': child,
            'appId': 'app.example'}).get_json()['deviceToken']
    chain = session.delete(f'{base}/phone-3', headers=session.csrf)
    assert [d['deviceId'] for d in chain.get_json()['pairedDevices']] == ['relay-1', 'leaf-1']
    assert session.delete(f'{base}/watch-1?withPaired=maybe', headers=session.csrf).status_code == 400


def test_remove_all_revokes_only_this_profiles_devices(session, db, owner):
    other = db.create_profile('alice', 'Alice')
    mine = [_pair(db, owner['id'], 'phone-1'), _pair(db, owner['id'], 'phone-2')]
    theirs = _pair(db, other['id'], 'phone-1', username='alice')
    resp = session.delete(f'{API}/profiles/{owner["id"]}/devices', headers=session.csrf)
    assert_response_conforms('delete', '/profiles/{profileId}/devices', resp)
    assert resp.get_json() == {'removed': 2}
    probe = app.test_client()
    assert [probe.get(f'{API}/client/me', headers={'Authorization': f'Bearer {t}'}).status_code for t in mine] == [401, 401]
    assert probe.get(f'{API}/client/me', headers={'Authorization': f'Bearer {theirs}'}).status_code == 200
    assert session.delete(f'{API}/profiles/99999/devices', headers=session.csrf).status_code == 404


# ---- pairing ----

def test_a_session_creates_a_code_that_a_device_claims_as_web(session, owner):
    resp = session.post(f'{API}/profiles/{owner["id"]}/pairing', headers=session.csrf)
    assert_response_conforms('post', '/profiles/{profileId}/pairing', resp, 201)
    assert resp.headers['Cache-Control'] == 'no-store'
    code = resp.get_json()
    assert code['username'] == 'owner' and code['qrPayload']['serverId'] and code['pin'] not in str(code['qrPayload'])
    claimed = _claim(app.test_client(), code, device_id='tablet-1')
    assert claimed.status_code == 201
    listed = session.get(f'{API}/profiles/{owner["id"]}/devices').get_json()['devices']
    assert listed[0]['pairedBy']['source'] == 'web_ui'
    assert session.post(f'{API}/profiles/99999/pairing', headers=session.csrf).status_code == 404


def test_a_code_created_by_a_device_names_that_device(session, db, owner):
    token = _pair(db, owner['id'], 'phone-1')
    code = app.test_client().post(f'{API}/client/me/pairing', headers={'Authorization': f'Bearer {token}'}).get_json()
    app.test_client().post(f'{API}/client/pair/claim', json={
        'qrToken': code['qrPayload']['qrToken'], 'deviceId': 'watch-1', 'deviceName': 'Watch', 'appId': 'app.example'})
    watch = next(d for d in session.get(f'{API}/profiles/{owner["id"]}/devices').get_json()['devices']
                 if d['deviceId'] == 'watch-1')
    assert watch['pairedBy'] == {'source': 'device', 'deviceId': 'phone-1', 'deviceName': 'Name phone-1'}


def test_an_api_token_cannot_create_a_code_but_can_manage_profiles(session, api_token, owner):
    headers = {'Authorization': f'Bearer {api_token}'}
    resp = app.test_client().post(f'{API}/profiles/{owner["id"]}/pairing', headers=headers)
    assert resp.status_code == 403
    assert app.test_client().get(f'{API}/profiles', headers=headers).status_code == 200
    created = app.test_client().post(f'{API}/profiles', json={'username': 'bobby'}, headers=headers)
    assert created.status_code == 201


# ---- requests used today ----

def _record(db, profile_id, count=2):
    db.create_podcast('requests-feed', 'https://example.com/requests.xml', 'Requests')
    pid = db.get_podcast_row('requests-feed')['id']
    db.record_client_requests(profile_id, None, [(pid, f'{i:012x}') for i in range(count)], 'prepare')
    return pid


@pytest.fixture
def ledger_feed(db):
    yield
    if db.get_podcast_row('requests-feed'):
        db.delete_podcast('requests-feed')
    db.get_connection().execute("UPDATE profiles SET requests_reset_at = NULL")
    db.get_connection().commit()


def test_profiles_show_the_requests_used_today(session, db, owner, ledger_feed):
    _record(db, owner['id'])
    listing = session.get(f'{API}/profiles')
    assert_response_conforms('get', '/profiles', listing)
    assert [p['requestsToday'] for p in listing.get_json()['profiles']] == [2]
    created = session.post(f'{API}/profiles', json={'username': 'listener2'}, headers=session.csrf)
    assert_response_conforms('post', '/profiles', created, 201)
    assert created.get_json()['requestsToday'] == 0
    patched = session.patch(f'{API}/profiles/{owner["id"]}', json={'displayName': 'Me'}, headers=session.csrf)
    assert_response_conforms('patch', '/profiles/{profileId}', patched)
    assert patched.get_json()['requestsToday'] == 2


def test_reset_sets_the_count_to_zero_and_the_profile_can_request_again(session, db, owner, ledger_feed):
    pid = _record(db, owner['id'])
    db.set_setting('client_requests_per_day', '2', is_default=False)
    assert db.requests_remaining_today(owner['id']) == 0
    response = session.post(f'{API}/profiles/{owner["id"]}/requests/reset', headers=session.csrf)
    assert_response_conforms('post', '/profiles/{profileId}/requests/reset', response)
    assert response.get_json()['requestsToday'] == 0
    assert db.requests_remaining_today(owner['id']) == 2
    assert db.get_connection().execute("SELECT COUNT(*) FROM client_processing_requests").fetchone()[0] == 2
    db.record_client_requests(owner['id'], None, [(pid, 'ffffffffffff')], 'prepare')
    assert session.get(f'{API}/profiles').get_json()['profiles'][0]['requestsToday'] == 1
    db.set_setting('client_requests_per_day', '50', is_default=False)


def test_reset_of_an_unknown_profile_is_404(session):
    assert session.post(f'{API}/profiles/9999/requests/reset', headers=session.csrf).status_code == 404


def test_reset_accepts_an_api_token_and_rejects_a_device_token(session, db, owner, api_token, ledger_feed):
    bearer = {'Authorization': f'Bearer {api_token}'}
    assert app.test_client().post(f'{API}/profiles/{owner["id"]}/requests/reset', headers=bearer).status_code == 200
    device = {'Authorization': f'Bearer {_pair(db, owner["id"], "phone-1")}'}
    assert app.test_client().post(f'{API}/profiles/{owner["id"]}/requests/reset', headers=device).status_code == 401
