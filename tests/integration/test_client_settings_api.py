"""GET and PUT /settings/client."""
import json

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device, profile_by_username
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('client_settings_api_test_', secret_key='client-settings-api-test-secret')

import database
from api import limiter
from client_api.addresses import normalize_address
from database.client_settings import CLIENT_BOOL_SETTINGS, CLIENT_INT_SETTINGS, CLIENT_LIMITS
from database.settings import SETTINGS_REGISTRY
from main_app import app
import secrets_crypto
from secrets_crypto import CryptoUnavailableError, is_ciphertext

PW = 'correct-password-123456'
URL = '/api/v1/settings/client'
CLIENT_KEYS = ['client_poke_access_tokens', 'client_server_name', 'client_addresses', 'client_feedback_mode', 'client_poke_allowed_hosts',
               *(v[0] for v in CLIENT_LIMITS.values()), *(v[0] for v in CLIENT_INT_SETTINGS.values()),
               *(v[0] for v in CLIENT_BOOL_SETTINGS.values())]


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    for table in ('device_tokens', 'pairing_codes', 'api_tokens', 'auth_failures'):
        conn.execute(f"DELETE FROM {table}")  # noqa: S608
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    d.set_setting('app_password', '')
    for key in CLIENT_KEYS:
        d.clear_setting(key)
    conn.execute("DELETE FROM device_tokens")
    conn.execute("DELETE FROM pairing_codes")
    conn.execute("DELETE FROM api_tokens")
    conn.commit()


@pytest.fixture
def session(db):
    client = app.test_client()
    assert client.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    client.csrf = {'X-CSRF-Token': client.get_cookie('minuspod_csrf').value}
    return client


@pytest.fixture
def token_headers(session):
    token = session.post('/api/v1/auth/tokens', json={'name': 'automation'}, headers=session.csrf).get_json()['token']
    return {'Authorization': f'Bearer {token}'}


def _put(session, body):
    return session.put(URL, json=body, headers=session.csrf)


def test_the_defaults_match_the_contract(session):
    resp = session.get(URL)
    assert_response_conforms('get', '/settings/client', resp)
    body = resp.get_json()
    assert body['serverName'] == 'MinusPod' and body['feedbackMode'] == 'review'
    assert body['deviceCanAddProcessedShow'] is True and body['retentionProtectInUse'] is True
    assert body['retentionProtectDays'] == 30 and body['pokeAllowedHosts'] == [] and body['pokePendingRequests'] == []
    assert body['limits'] == {
        'profiles': 50, 'devicesPerProfile': 25, 'sessionsPerProfile': 500000, 'sessionArchiveBytesPerProfile': 1073741824,
        'itemsPerProfile': 200000,
        'itemBytesPerProfile': 67108864, 'statisticsRowsPerProfile': 1000000, 'eventRetentionDays': 30,
        'latestPerRequest': 10, 'pairingCodeMinutes': 10, 'pairingPinAttempts': 5, 'requestsPerDay': 50,
        'newFeedsPerDay': 50}
    assert len(body['addresses']) == 1


def test_a_change_round_trips_without_a_restart(session, db):
    body = {'serverName': 'Home', 'feedbackMode': 'direct', 'deviceCanAddProcessedShow': False,
            'retentionProtectInUse': False, 'retentionProtectDays': 90,
            'addresses': ['https://minuspod.example.com', 'http://192.168.1.20:8000/'],
            'limits': {'profiles': 7, 'devicesPerProfile': 3, 'pairingCodeMinutes': 5, 'pairingPinAttempts': 4,
                       'sessionsPerProfile': 20000, 'sessionArchiveBytesPerProfile': 20000000, 'itemsPerProfile': 30000, 'itemBytesPerProfile': 9000000,
                       'statisticsRowsPerProfile': 200000, 'eventRetentionDays': 14, 'latestPerRequest': 20,
                       'requestsPerDay': 100, 'newFeedsPerDay': 20}}
    resp = _put(session, body)
    assert_response_conforms('put', '/settings/client', resp)
    saved = session.get(URL).get_json()
    assert resp.get_json() == saved
    assert saved['serverName'] == 'Home' and saved['feedbackMode'] == 'direct'
    assert saved['addresses'] == ['https://minuspod.example.com', 'http://192.168.1.20:8000']
    assert saved['limits'] == body['limits'] and saved['retentionProtectDays'] == 90
    assert saved['deviceCanAddProcessedShow'] is False and saved['retentionProtectInUse'] is False
    assert db.get_setting('client_max_profiles') == '7'


def test_a_partial_body_changes_only_what_it_names(session):
    _put(session, {'limits': {'profiles': 9}})
    body = _put(session, {'serverName': 'Other'}).get_json()
    assert body['limits']['profiles'] == 9 and body['serverName'] == 'Other'


@pytest.mark.parametrize('body', [
    {'limits': {'profiles': 0}}, {'limits': {'profiles': 501}}, {'limits': {'devicesPerProfile': 101}},
    {'limits': {'pairingPinAttempts': 2}}, {'limits': {'pairingPinAttempts': 11}},
    {'limits': {'pairingCodeMinutes': 61}}, {'limits': {'sessionsPerProfile': 9999}},
    {'limits': {'sessionArchiveBytesPerProfile': 16777215}}, {'limits': {'sessionArchiveBytesPerProfile': 68719476737}},
    {'limits': {'sessionArchiveBytesPerProfile': '1073741824'}},
    {'limits': {'itemBytesPerProfile': 8388607}}, {'limits': {'statisticsRowsPerProfile': 10000001}},
    {'limits': {'latestPerRequest': 51}}, {'limits': {'requestsPerDay': 1001}}, {'limits': {'eventRetentionDays': 366}},
    {'limits': {'profiles': '5'}}, {'limits': {'profiles': True}}, {'limits': {'profiles': 5.5}}, {'limits': 5},
    {'retentionProtectDays': 0}, {'feedbackMode': 'auto'}, {'deviceCanAddProcessedShow': 'yes'},
    {'serverName': ''}, {'serverName': 'x' * 65}, {'serverName': 5}, {'addresses': 'https://x.example.com'},
    {'pokeAllowedHosts': 'ntfy.example.com'}, {'pokeAllowedHosts': [{'host': 'https://ntfy.example.com/x'}]},
])
def test_an_out_of_range_or_malformed_value_is_400_and_changes_nothing(session, body):
    before = session.get(URL).get_json()
    assert _put(session, {'serverName': 'Changed', **body}).status_code == 400
    assert session.get(URL).get_json() == before


def test_a_body_that_is_not_an_object_is_400(session):
    assert _put(session, ['x']).status_code == 400


@pytest.mark.parametrize('address,accepted', [
    ('http://8.8.4.4:8000', False),
    ('https://8.8.4.4:8000', True),
    ('http://192.168.1.20:8000', True),
    ('http://10.0.0.5', True),
    ('http://172.16.4.4', True),
    ('http://100.64.1.2:8000', True),
    ('http://100.127.255.254', True),
    ('http://100.128.0.1', False),
    ('http://127.0.0.1:8000', True),
    ('http://169.254.10.10', True),
    ('http://[::1]:8000', True),
    ('http://[fd7a:115c:a1e0::1]', True),
    ('http://[2606:4700::1111]', False),
    ('http://minuspod.local:8000', True),
    ('http://minuspod', True),
    ('http://localhost:8000', True),
    ('http://minuspod.example.com', False),
    ('https://minuspod.example.com', True),
    ('http://minuspod.local.example.com', False),
    ('ftp://minuspod.local', False),
    ('minuspod.local', False),
    ('https://user:pw@minuspod.example.com', False),
    ('https://minuspod.example.com/?a=1', False),
    ('https://', False),
    ('', False),
])
def test_the_https_rule_for_addresses(session, address, accepted):
    assert (_put(session, {'addresses': [address]}).status_code == 200) is accepted
    assert (normalize_address(address)[1] is None) is accepted


def test_an_api_token_cannot_change_addresses_but_can_resend_them_or_change_a_limit(session, token_headers):
    assert _put(session, {'addresses': ['https://minuspod.example.com']}).status_code == 200
    client = app.test_client()
    changed = client.put(URL, json={'addresses': ['https://other.example.com']}, headers=token_headers)
    assert changed.status_code == 403
    same = client.put(URL, json=session.get(URL).get_json(), headers=token_headers)
    assert same.status_code == 200, same.get_data(as_text=True)
    ok = client.put(URL, json={'limits': {'devicesPerProfile': 4}}, headers=token_headers)
    assert ok.status_code == 200 and ok.get_json()['limits']['devicesPerProfile'] == 4
    assert session.get(URL).get_json()['addresses'] == ['https://minuspod.example.com']


def test_an_api_token_cannot_change_the_poke_allowlist_but_a_session_can(session, token_headers, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-passphrase-for-poke-tokens')
    client = app.test_client()
    body = {'pokeAllowedHosts': [{'host': 'ntfy.example.com'}]}
    assert client.put(URL, json=body, headers=token_headers).status_code == 403
    done = _put(session, {'pokeAllowedHosts': [{'host': 'NTFY.example.com', 'accessToken': 'tk_secret_value'}]})
    assert done.status_code == 200 and done.get_json()['pokeAllowedHosts'] == [{'host': 'ntfy.example.com'}]
    assert client.put(URL, json=body, headers=token_headers).status_code == 200
    assert database.Database().get_secret('client_poke_access_tokens') == '{"ntfy.example.com": "tk_secret_value"}'
    assert client.put(URL, json={'pokeAllowedHosts': [{'host': 'ntfy.example.com', 'accessToken': None}]},
                      headers=token_headers).status_code == 403


def test_a_poke_token_is_encrypted_never_returned_and_follows_its_host(session, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-passphrase-for-poke-tokens')
    secret = 'tk_secret_value'
    _put(session, {'pokeAllowedHosts': [{'host': 'ntfy.example.com', 'accessToken': secret},
                                        {'host': 'push.example.com', 'accessToken': 'tk_other_value'}]})
    assert secret not in db.get_setting('client_poke_allowed_hosts')
    assert is_ciphertext(db.get_setting('client_poke_access_tokens'))
    for resp in (session.get(URL), _put(session, {'serverName': 'Home'}), session.get('/api/v1/settings')):
        assert secret not in resp.get_data(as_text=True) and 'tk_other_value' not in resp.get_data(as_text=True)
    _put(session, {'pokeAllowedHosts': [{'host': 'ntfy.example.com'}, {'host': 'push.example.com', 'accessToken': None}]})
    assert json.loads(db.get_secret('client_poke_access_tokens')) == {'ntfy.example.com': secret}
    _put(session, {'pokeAllowedHosts': [{'host': 'push.example.com'}]})
    assert db.get_setting('client_poke_access_tokens') is None


def test_a_poke_token_survives_a_passphrase_rotation(session, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-passphrase-for-poke-tokens')
    secrets_crypto.reset_cache()
    _put(session, {'pokeAllowedHosts': [{'host': 'ntfy.example.com', 'accessToken': 'tk_secret_value'}]})
    assert secrets_crypto.rotate(db, 'test-passphrase-for-poke-tokens', 'next-passphrase-for-poke') >= 1
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'next-passphrase-for-poke')
    secrets_crypto.reset_cache()
    assert json.loads(db.get_secret('client_poke_access_tokens')) == {'ntfy.example.com': 'tk_secret_value'}
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-passphrase-for-poke-tokens')
    secrets_crypto.reset_cache()


def test_an_access_token_without_a_passphrase_is_400_and_changes_nothing(session, db, monkeypatch):
    monkeypatch.setattr(database.Database, 'set_secret',
                        lambda *_a: (_ for _ in ()).throw(CryptoUnavailableError()))
    resp = _put(session, {'serverName': 'Changed', 'pokeAllowedHosts': [{'host': 'ntfy.example.com', 'accessToken': 'x'}]})
    assert resp.status_code == 400 and 'passphrase' in resp.get_json()['error']
    assert session.get(URL).get_json()['serverName'] == 'MinusPod'


def test_a_lowered_device_limit_deletes_nothing_and_blocks_a_new_claim(session, db):
    owner = profile_by_username(db, 'owner')
    tokens = [issue_device(db, owner['id'], device, app_id='app.example')['token']
              for device in ('phone-1', 'phone-2', 'phone-3')]
    assert _put(session, {'limits': {'devicesPerProfile': 1}}).status_code == 200
    assert len(db.list_devices(owner['id'])) == 3
    code = db.create_pairing_code(owner['id'])
    resp = app.test_client().post('/api/v1/client/pair/claim', json={
        'username': 'owner', 'pin': code['pin'], 'deviceId': 'phone-4', 'deviceName': 'P4', 'appId': 'app.example'})
    assert resp.status_code == 409 and resp.get_json()['code'] == 'limit_reached'
    caps = app.test_client().get('/api/v1/client/capabilities', headers={'Authorization': f'Bearer {tokens[0]}'})
    assert caps.get_json()['limits']['devicesPerProfile'] == 1


def test_a_changed_pairing_lifetime_applies_to_the_next_code(session, db):
    owner = profile_by_username(db, 'owner')
    first = db.create_pairing_code(owner['id'])
    assert _put(session, {'limits': {'pairingCodeMinutes': 1}}).status_code == 200
    second = db.create_pairing_code(owner['id'])
    from utils.time import parse_iso_utc
    minutes = (parse_iso_utc(second['expires_at']) - parse_iso_utc(first['expires_at'])).total_seconds() / 60
    assert -10 < minutes < -8  # 1 minute against 10 minutes, created a moment apart


def test_capabilities_and_pairing_read_the_settings(session, db):
    owner = profile_by_username(db, 'owner')
    assert _put(session, {'serverName': 'Home', 'addresses': ['https://minuspod.example.com'],
                          'feedbackMode': 'direct', 'limits': {'latestPerRequest': 12}}).status_code == 200
    code = db.create_pairing_code(owner['id'])
    claimed = app.test_client().post('/api/v1/client/pair/claim', json={
        'username': 'owner', 'pin': code['pin'], 'deviceId': 'phone-1', 'deviceName': 'P', 'appId': 'app.example'})
    body = claimed.get_json()
    assert body['server']['name'] == 'Home' and body['addresses'] == ['https://minuspod.example.com']
    caps = app.test_client().get('/api/v1/client/capabilities', headers={'Authorization': f'Bearer {body["deviceToken"]}'})
    assert caps.get_json()['limits']['latestPerRequest'] == 12 and caps.get_json()['features']['feedbackMode'] == 'direct'


def test_every_setting_has_a_registry_entry_and_stays_out_of_the_general_payload():
    for key in CLIENT_KEYS:
        assert key in SETTINGS_REGISTRY and SETTINGS_REGISTRY[key].payload_key is None


HOSTS = [{'host': 'ntfy.example.com'}]


def _store_tokens(session, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-passphrase-for-poke-tokens')
    secrets_crypto.reset_cache()
    assert _put(session, {'pokeAllowedHosts': [{'host': 'ntfy.example.com', 'accessToken': 'tk_secret_value'}]}).status_code == 200
    return db.get_setting('client_poke_access_tokens')


def _lock(monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'some-other-wrong-passphrase')
    secrets_crypto.reset_cache()


def _assert_unreadable_rules(session, db, raw):
    hosts_before = db.get_setting('client_poke_allowed_hosts')
    ok = _put(session, {'limits': {'devicesPerProfile': 3}, 'pokeAllowedHosts': HOSTS})
    assert ok.status_code == 200 and session.get(URL).status_code == 200
    assert db.get_setting('client_poke_access_tokens') == raw
    for body in ({'pokeAllowedHosts': HOSTS + [{'host': 'push.example.com'}]},
                 {'pokeAllowedHosts': [{'host': 'ntfy.example.com', 'accessToken': 'tk_new_value'}]},
                 {'pokeAllowedHosts': []}):
        bad = _put(session, {'serverName': 'Changed', **body})
        assert bad.status_code == 400 and 'cannot be read' in bad.get_json()['error']
        assert db.get_setting('client_poke_access_tokens') == raw
        assert db.get_setting('client_poke_allowed_hosts') == hosts_before
    assert session.get(URL).get_json()['serverName'] == 'MinusPod'


def test_undecryptable_poke_tokens_are_never_overwritten_or_cleared(session, db, monkeypatch):
    raw = _store_tokens(session, db, monkeypatch)
    _lock(monkeypatch)
    try:
        _assert_unreadable_rules(session, db, raw)
    finally:
        monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-passphrase-for-poke-tokens')
        secrets_crypto.reset_cache()


@pytest.mark.parametrize('plain', ['not json', '["a"]'])
def test_poke_tokens_that_decrypt_to_invalid_json_are_treated_as_unreadable(session, db, monkeypatch, plain):
    _store_tokens(session, db, monkeypatch)
    db.set_secret('client_poke_access_tokens', plain)
    raw = db.get_setting('client_poke_access_tokens')
    _assert_unreadable_rules(session, db, raw)


def test_an_unchanged_host_list_without_access_tokens_writes_no_secret(session, db, monkeypatch, token_headers):
    raw = _store_tokens(session, db, monkeypatch)
    calls = []
    monkeypatch.setattr(database.Database, 'set_secret', lambda *a: calls.append(a))
    monkeypatch.setattr(database.Database, 'clear_secret', lambda *a: calls.append(a))
    assert _put(session, {'pokeAllowedHosts': HOSTS, 'serverName': 'Home'}).status_code == 200
    assert app.test_client().put(URL, json={'pokeAllowedHosts': HOSTS}, headers=token_headers).status_code == 200
    assert not calls and db.get_setting('client_poke_access_tokens') == raw


def test_addresses_are_default_follows_the_stored_list(session):
    first = session.get(URL)
    assert_response_conforms('get', '/settings/client', first)
    assert first.get_json()['addressesAreDefault'] is True
    stored = _put(session, {'addresses': ['https://minuspod.example.com']})
    assert_response_conforms('put', '/settings/client', stored)
    assert stored.get_json()['addressesAreDefault'] is False
    assert session.get(URL).get_json()['addressesAreDefault'] is False
    cleared = _put(session, {'addresses': []}).get_json()
    assert cleared['addressesAreDefault'] is True and len(cleared['addresses']) == 1
    assert cleared['addresses'] != ['https://minuspod.example.com']


def test_a_sent_addresses_are_default_is_ignored(session):
    body = _put(session, {'addressesAreDefault': False}).get_json()
    assert body['addressesAreDefault'] is True
    stored = _put(session, {'addresses': ['https://minuspod.example.com'], 'addressesAreDefault': True}).get_json()
    assert stored['addressesAreDefault'] is False


def test_an_api_token_may_resend_the_default_or_an_empty_list_but_not_change_a_stored_list(session, token_headers):
    client = app.test_client()
    default = session.get(URL).get_json()
    assert client.put(URL, json={'addresses': default['addresses']}, headers=token_headers).status_code == 200
    assert client.put(URL, json={'addresses': []}, headers=token_headers).status_code == 200
    assert _put(session, {'addresses': ['https://minuspod.example.com']}).status_code == 200
    assert client.put(URL, json={'addresses': []}, headers=token_headers).status_code == 403
    assert session.get(URL).get_json()['addresses'] == ['https://minuspod.example.com']
