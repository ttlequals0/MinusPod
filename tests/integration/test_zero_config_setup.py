"""Zero-config setup: generated setup token, setup routes, generated key and saved feed address."""
from tests.app_bootstrap import bootstrap, authenticate_test_client
_test_data_dir = bootstrap('zero_config_setup_test_', secret_key='zero-config-secret')
import logging

import pytest
from werkzeug.security import generate_password_hash

import secrets_crypto
from api import limiter
from api import setup as setup_routes
from api.auth_state import _announced_setup_tokens, announce_generated_setup_token, effective_setup_token, ensure_generated_setup_token
from database import Database
from main_app import app

PW = 'correct-password-123456'
REMOTE = '93.184.216.34'
LAN = '192.168.1.20'
TOKEN_KEY = 'generated_setup_token'
SETTING_KEYS = ('app_password', TOKEN_KEY, 'base_url', 'setup_completed', 'encryption_key_backup_acknowledged')


@pytest.fixture
def db(monkeypatch):
    d = Database()
    for key in SETTING_KEYS:
        d.get_connection().execute("DELETE FROM settings WHERE key = ?", (key,))
    d.get_connection().commit()
    d.record_auth_success('setup:' + REMOTE)
    _announced_setup_tokens.clear()
    app.config['TESTING'] = True
    limiter.enabled = False
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'true')
    for name in ('MINUSPOD_SETUP_TOKEN', 'BASE_URL', 'SESSION_COOKIE_SECURE', 'MINUSPOD_MASTER_PASSPHRASE'):
        monkeypatch.delenv(name, raising=False)
    secrets_crypto.reset_cache()
    yield d
    limiter.enabled = True
    for key in SETTING_KEYS:
        d.get_connection().execute("DELETE FROM settings WHERE key = ?", (key,))
    d.get_connection().commit()
    secrets_crypto.reset_cache()


@pytest.fixture
def client(db):
    ensure_generated_setup_token(db)
    with app.test_client() as c:
        yield c


def _status(client, peer=REMOTE):
    return client.get('/api/v1/auth/status', environ_base={'REMOTE_ADDR': peer}).get_json()


def _put(client, peer, token=None, password=PW):
    headers = {'X-MinusPod-Setup-Token': token} if token is not None else {}
    return client.put('/api/v1/auth/password', json={'newPassword': password},
                      headers=headers, environ_base={'REMOTE_ADDR': peer})


def _signed_in(client, db):
    db.set_setting('app_password', generate_password_hash(PW))
    return authenticate_test_client(client)


# ---- Part A: generated setup token ----

def test_generated_token_is_long_stored_and_shared(db):
    token, source = effective_setup_token(db, create=True)
    assert source == 'generated' and len(token) >= 43
    assert db.get_setting(TOKEN_KEY) == token
    assert effective_setup_token(Database()) == (token, 'generated')


def test_anonymous_status_never_creates_the_token(db):
    with app.test_client() as c:
        body = _status(c)
        assert _put(c, REMOTE, 'x').status_code == 403
    assert db.get_setting(TOKEN_KEY) is None
    assert (body['setupAccess'], body['setupTokenSource']) == ('unavailable', None)
    assert effective_setup_token(db) == (None, None)


def test_status_performs_no_write_without_a_token_row(db):
    conn = db.get_connection()
    before = conn.total_changes
    with app.test_client() as c:
        _status(c)
    assert db.get_setting(TOKEN_KEY) is None
    assert conn.total_changes == before


def test_startup_ensure_makes_status_report_token_access(db):
    ensure_generated_setup_token(db)
    token = db.get_setting(TOKEN_KEY)
    assert token
    with app.test_client() as c:
        body = _status(c)
    assert (body['setupAccess'], body['setupTokenSource']) == ('token', 'generated')
    ensure_generated_setup_token(db)
    assert db.get_setting(TOKEN_KEY) == token


def test_status_discloses_the_source_not_the_token(client, db):
    body = _status(client)
    assert (body['setupAccess'], body['setupTokenSource']) == ('token', 'generated')
    assert db.get_setting(TOKEN_KEY) not in str(body)


def test_generated_token_sets_the_password_and_is_deleted(client, db):
    token = effective_setup_token(db, create=True)[0]
    assert _put(client, REMOTE, 'wrong').status_code == 403
    assert _put(client, REMOTE).status_code == 403
    assert _put(client, REMOTE, token).status_code == 200
    assert db.get_setting('app_password')
    assert db.get_setting(TOKEN_KEY) is None
    body = _status(client)
    assert (body['setupAccess'], body['setupTokenSource']) == (None, None)


def test_a_stale_token_row_is_ignored_once_a_password_exists(db):
    db.set_setting('app_password', generate_password_hash(PW))
    db.set_setting(TOKEN_KEY, 'stale-token')
    assert effective_setup_token(db) == (None, None)
    assert db.get_or_create_generated_setup_token('candidate') is None


def test_env_token_wins_and_keeps_its_semantics(client, db, monkeypatch):
    db.clear_setting(TOKEN_KEY)
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', 'env-token')
    assert effective_setup_token(db) == ('env-token', 'env')
    assert _status(client)['setupTokenSource'] == 'env'
    assert db.get_setting(TOKEN_KEY) is None
    assert _put(client, REMOTE, 'env-token').status_code == 200


def test_env_token_gates_even_when_auth_is_not_required(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'false')
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', 'env-token')
    assert _put(client, REMOTE, 'nope').status_code == 403
    assert _put(client, REMOTE, 'env-token').status_code == 200


def test_no_generated_token_when_auth_is_not_required(client, db, monkeypatch):
    db.clear_setting(TOKEN_KEY)
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'false')
    body = _status(client)
    assert (body['setupAccess'], body['setupTokenSource']) == ('none', None)
    assert db.get_setting(TOKEN_KEY) is None


def test_direct_loopback_needs_no_token_but_forwarded_does(client, db):
    assert _status(client, '127.0.0.1')['setupAccess'] == 'none'
    resp = client.get('/api/v1/auth/status', headers={'X-Forwarded-For': REMOTE},
                      environ_base={'REMOTE_ADDR': '127.0.0.1'})
    assert resp.get_json()['setupAccess'] == 'token'
    assert _put(client, '127.0.0.1').status_code == 200


def test_private_peer_needs_no_token_by_default(client, db):
    body = _status(client, LAN)
    assert (body['setupAccess'], body['setupTokenSource']) == ('none', 'generated')
    assert _put(client, LAN).status_code == 200


def test_wrong_generated_tokens_lock_out_a_public_ip(client, db):
    token = effective_setup_token(db, create=True)[0]
    for _ in range(5):
        assert _put(client, REMOTE, 'nope').status_code == 403
    assert _put(client, REMOTE, token).status_code == 429
    assert not db.get_setting('app_password')


def test_private_peers_are_not_locked_out_when_a_token_is_required(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN_REQUIRED', 'true')
    token = effective_setup_token(db, create=True)[0]
    for _ in range(6):
        assert _put(client, LAN, 'nope').status_code == 403
    assert _put(client, LAN, token).status_code == 200


# peer, forwarded header, env token, required flag -> access needed. Status and the password route must agree.
PEERS = {'loopback': '127.0.0.1', 'private': LAN, 'linklocal': '169.254.1.5', 'public': REMOTE,
         'mapped-private': '::ffff:192.168.1.20', 'unparseable': 'not-an-ip', 'cgnat': '100.64.1.1',
         'documentation': '203.0.113.5'}


@pytest.mark.parametrize('peer', sorted(PEERS))
@pytest.mark.parametrize('forwarded', [False, True])
@pytest.mark.parametrize('env_token', [None, 'env-token'])
@pytest.mark.parametrize('required', [None, 'true'])
def test_tokenless_setup_matrix(client, db, monkeypatch, peer, forwarded, env_token, required):
    if env_token:
        monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', env_token)
    if required:
        monkeypatch.setenv('MINUSPOD_SETUP_TOKEN_REQUIRED', required)
    address = PEERS[peer]
    headers = {'X-Forwarded-For': REMOTE} if forwarded else {}
    direct_loopback = peer == 'loopback' and not forwarded
    tokenless_private = (peer in ('private', 'linklocal', 'mapped-private') and not forwarded
                         and not env_token and not required)
    expected = 'none' if direct_loopback or tokenless_private else 'token'
    status = client.get('/api/v1/auth/status', headers=headers, environ_base={'REMOTE_ADDR': address})
    assert status.get_json()['setupAccess'] == expected
    resp = client.put('/api/v1/auth/password', json={'newPassword': PW}, headers=headers,
                      environ_base={'REMOTE_ADDR': address})
    assert (resp.status_code == 200) == (expected == 'none')
    if expected == 'token':
        assert resp.status_code == 403
        assert not db.get_setting('app_password')


def test_a_set_password_closes_tokenless_setup(client, db):
    db.set_setting('app_password', generate_password_hash(PW))
    assert _status(client, LAN)['setupAccess'] is None
    assert _put(client, LAN).status_code in (401, 403)


def test_token_is_logged_once_while_no_password_exists(db, caplog, monkeypatch):
    monkeypatch.setattr('api.auth_state.running_in_container', lambda: True)
    token = effective_setup_token(db, create=True)[0]
    with caplog.at_level(logging.WARNING, logger='podcast.api'):
        announce_generated_setup_token(db)
        announce_generated_setup_token(db)
    lines = [r for r in caplog.records if token in r.getMessage()]
    assert len(lines) == 1 and lines[0].levelno == logging.WARNING
    assert 'docker compose logs' in lines[0].getMessage()
    assert 'needs no token from a private network' in lines[0].getMessage()


def test_log_hint_names_the_log_file_not_the_container_command_outside_docker(db, caplog, monkeypatch):
    monkeypatch.setattr('api.auth_state.running_in_container', lambda: False)
    token = effective_setup_token(db, create=True)[0]
    with caplog.at_level(logging.WARNING, logger='podcast.api'):
        announce_generated_setup_token(db)
    line = next(r.getMessage() for r in caplog.records if token in r.getMessage())
    assert 'docker' not in line


@pytest.mark.parametrize('in_container, log_file, expected', [
    (True, None, 'container'),
    (True, '/var/log/minuspod.log', 'container'),
    (False, '/var/log/minuspod.log', 'file'),
    (False, None, 'console'),
])
def test_status_reports_where_the_generated_token_is_logged(client, monkeypatch, in_container, log_file, expected):
    monkeypatch.setattr('api.auth_state.running_in_container', lambda: in_container)
    if log_file:
        monkeypatch.setenv('MINUSPOD_LOG_FILE', log_file)
    else:
        monkeypatch.delenv('MINUSPOD_LOG_FILE', raising=False)
    body = _status(client, REMOTE)
    assert body['setupLogLocation'] == expected
    assert '/var/log' not in str(body)


def test_status_hides_the_log_location_once_a_password_is_set(client, db):
    db.set_setting('app_password', generate_password_hash(PW))
    assert _status(client, REMOTE)['setupLogLocation'] is None


def test_required_flag_keeps_the_previous_log_wording(db, caplog, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN_REQUIRED', 'true')
    with caplog.at_level(logging.WARNING, logger='podcast.api'):
        announce_generated_setup_token(db)
    assert 'enter this setup token on the setup page' in caplog.text
    assert 'private network' not in caplog.text


def test_token_is_not_logged_once_a_password_exists_or_for_an_env_token(db, caplog, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', 'env-token')
    with caplog.at_level(logging.DEBUG):
        announce_generated_setup_token(db)
    monkeypatch.delenv('MINUSPOD_SETUP_TOKEN')
    db.set_setting('app_password', generate_password_hash(PW))
    with caplog.at_level(logging.DEBUG):
        announce_generated_setup_token(db)
    assert 'setup token' not in caplog.text and 'env-token' not in caplog.text
    assert db.get_setting(TOKEN_KEY) is None


def test_removing_the_password_makes_and_announces_a_new_token(client, db, caplog):
    headers = _signed_in(client, db)
    db.clear_setting(TOKEN_KEY)
    with caplog.at_level(logging.WARNING, logger='podcast.api'):
        resp = client.put('/api/v1/auth/password', json={'currentPassword': PW, 'newPassword': ''},
                          headers=headers)
    assert resp.status_code == 200
    token = db.get_setting(TOKEN_KEY)
    assert token and token in caplog.text


# ---- Part D: setup state ----

def test_status_setup_complete_for_an_authenticated_caller(client, db):
    _signed_in(client, db)
    assert client.get('/api/v1/auth/status').get_json()['setupComplete'] is False
    db.set_setting('setup_completed', 'true')
    status = client.get('/api/v1/auth/status').get_json()
    assert status['setupComplete'] is True
    assert status['setupComplete'] == client.get('/api/v1/setup/state').get_json()['complete']


def test_status_setup_complete_is_null_when_unauthenticated(client, db):
    db.set_setting('app_password', generate_password_hash(PW))
    db.set_setting('setup_completed', 'true')
    body = client.get('/api/v1/auth/status').get_json()
    assert (body['authenticated'], body['setupComplete']) == (False, None)


def test_status_setup_complete_when_auth_is_not_required(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'false')
    db.set_setting('setup_completed', 'true')
    body = client.get('/api/v1/auth/status').get_json()
    assert (body['authenticated'], body['setupComplete']) == (True, True)


def test_setup_state_for_a_fresh_install(client, db, monkeypatch):
    monkeypatch.setattr(setup_routes, 'llm_disabled', lambda: False)
    monkeypatch.setattr(setup_routes, 'get_api_key', lambda: None)
    _signed_in(client, db)
    body = client.get('/api/v1/setup/state').get_json()
    assert body == {
        'complete': False,
        'baseUrl': {'value': 'http://localhost:8000', 'source': 'default'},
        'encryptionKey': {'source': 'none', 'backupAcknowledged': False},
        'llmConfigured': False,
    }


@pytest.mark.parametrize('disabled, key, model, expected', [
    (False, 'sk-x', 'm', True), (False, None, 'm', False), (True, None, '', True), (False, 'sk-x', '', False),
])
def test_llm_configured(client, db, monkeypatch, disabled, key, model, expected):
    monkeypatch.setattr(setup_routes, 'llm_disabled', lambda: disabled)
    monkeypatch.setattr(setup_routes, 'get_api_key', lambda: key)
    monkeypatch.setattr(db, 'get_setting', lambda k, _real=db.get_setting: model if k == 'claude_model' else _real(k))
    _signed_in(client, db)
    assert client.get('/api/v1/setup/state').get_json()['llmConfigured'] is expected


def test_setup_complete_needs_a_session_and_csrf(client, db):
    assert client.post('/api/v1/setup/complete').status_code in (401, 503)
    headers = _signed_in(client, db)
    assert client.post('/api/v1/setup/complete').status_code == 403
    resp = client.post('/api/v1/setup/complete', headers=headers)
    assert (resp.status_code, resp.get_json()) == (200, {'complete': True})
    assert client.get('/api/v1/setup/state').get_json()['complete'] is True


# ---- Part B: encryption key routes ----

def _generate_key(db):
    secrets_crypto.key_file_path().unlink(missing_ok=True)
    secrets_crypto.reset_cache()
    assert secrets_crypto.ensure_generated_key(db)


def test_key_is_returned_only_for_a_generated_key(client, db, monkeypatch):
    headers = _signed_in(client, db)
    assert client.get('/api/v1/setup/encryption-key').status_code == 404
    assert client.post('/api/v1/setup/encryption-key/acknowledge', headers=headers).status_code == 404
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'from-env')
    assert client.get('/api/v1/setup/encryption-key').status_code == 404


def test_generated_key_is_shown_and_acknowledged(client, db):
    db.get_connection().execute("DELETE FROM settings WHERE key = 'app_password'")
    _generate_key(db)
    headers = _signed_in(client, db)
    resp = client.get('/api/v1/setup/encryption-key')
    assert resp.status_code == 200
    assert resp.get_json() == {'key': secrets_crypto.key_file_path().read_text().strip()}
    assert resp.headers['Cache-Control'] == 'no-store'
    state = client.get('/api/v1/setup/state').get_json()['encryptionKey']
    assert state == {'source': 'generated', 'backupAcknowledged': False}
    assert client.post('/api/v1/setup/encryption-key/acknowledge').status_code == 403
    ack = client.post('/api/v1/setup/encryption-key/acknowledge', headers=headers)
    assert (ack.status_code, ack.get_json()) == (200, {'backupAcknowledged': True})
    assert client.get('/api/v1/setup/state').get_json()['encryptionKey']['backupAcknowledged'] is True


def test_key_needs_a_password_and_a_session_not_a_token(client, db):
    _generate_key(db)
    assert client.get('/api/v1/setup/encryption-key', environ_base={'REMOTE_ADDR': LAN}).status_code in (409, 503)
    db.set_setting('app_password', generate_password_hash(PW))
    token = db.create_api_token('scripts')['token']
    for method, path in (('get', '/api/v1/setup/encryption-key'),
                         ('post', '/api/v1/setup/encryption-key/acknowledge')):
        resp = getattr(app.test_client(), method)(path, headers={'Authorization': f'Bearer {token}'})
        assert resp.status_code == 403
        assert 'session' in resp.get_json()['error']


def test_key_is_not_in_the_config_export_or_the_database(client, db):
    from config_transfer import EXCLUDED_SETTINGS, PORTABLE_SETTINGS
    _generate_key(db)
    key = secrets_crypto.key_file_path().read_text().strip()
    assert not {TOKEN_KEY, 'base_url', 'setup_completed', 'encryption_key_backup_acknowledged'} & PORTABLE_SETTINGS
    assert {TOKEN_KEY, 'base_url'} <= EXCLUDED_SETTINGS
    stored = [r[0] for r in db.get_connection().execute("SELECT value FROM settings")]
    assert key not in stored


# ---- Part C: saved feed address ----

def test_put_base_url_saves_normalizes_and_reports(client, db):
    headers = _signed_in(client, db)
    resp = client.put('/api/v1/settings/base-url', json={'baseUrl': 'http://your-server:8000/'}, headers=headers)
    assert resp.status_code == 200
    assert resp.get_json() == {'baseUrl': {'value': 'http://your-server:8000', 'source': 'saved'}}
    assert db.get_setting('base_url') == 'http://your-server:8000'
    state = client.get('/api/v1/setup/state').get_json()
    assert state['baseUrl'] == {'value': 'http://your-server:8000', 'source': 'saved'}
    status = client.get('/api/v1/system/status').get_json()['settings']
    assert (status['baseUrl'], status['baseUrlSource']) == ('http://your-server:8000', 'saved')


@pytest.mark.parametrize('body', [{}, {'baseUrl': ''}, {'baseUrl': 5}, {'baseUrl': 'ftp://x'},
                                  {'baseUrl': 'http://x/?a=1'}, {'baseUrl': 'http://u:p@x'}, [1]])
def test_put_base_url_rejects_bad_input(client, db, body):
    headers = _signed_in(client, db)
    assert client.put('/api/v1/settings/base-url', json=body, headers=headers).status_code == 400
    assert db.get_setting('base_url') is None


def test_put_base_url_is_refused_while_env_is_set(client, db, monkeypatch):
    headers = _signed_in(client, db)
    monkeypatch.setenv('BASE_URL', 'https://pods.example.com')
    resp = client.put('/api/v1/settings/base-url', json={'baseUrl': 'http://x.local'}, headers=headers)
    assert resp.status_code == 409
    assert db.get_setting('base_url') is None
    status = client.get('/api/v1/system/status').get_json()['settings']
    assert (status['baseUrl'], status['baseUrlSource']) == ('https://pods.example.com', 'env')


def test_put_base_url_is_session_only_and_logs_the_change(client, db, caplog):
    db.set_setting('app_password', generate_password_hash(PW))
    token = db.create_api_token('base-url-scripts')['token']
    resp = app.test_client().put('/api/v1/settings/base-url', json={'baseUrl': 'http://x.local'},
                                 headers={'Authorization': f'Bearer {token}'})
    assert resp.status_code == 403 and db.get_setting('base_url') is None
    headers = authenticate_test_client(client)
    db.set_setting('base_url', 'http://old.test')
    with caplog.at_level(logging.INFO, logger='podcast.api'):
        assert client.put('/api/v1/settings/base-url', json={'baseUrl': 'http://new.test'},
                          headers=headers).status_code == 200
    assert 'from http://old.test to http://new.test' in caplog.text


def test_put_base_url_needs_csrf(client, db):
    _signed_in(client, db)
    assert client.put('/api/v1/settings/base-url', json={'baseUrl': 'http://x.local'}).status_code == 403


def _session_set_cookie(resp):
    return next(c for c in resp.headers.getlist('Set-Cookie') if c.startswith('session='))


@pytest.mark.parametrize('saved, secure', [('http://x.local:8000', False), ('https://x.example.com', True)])
def test_session_cookie_secure_follows_the_saved_address(client, db, saved, secure):
    db.set_setting('app_password', generate_password_hash(PW))
    db.set_setting('base_url', saved)
    resp = client.post('/api/v1/auth/login', json={'password': PW}, environ_base={'REMOTE_ADDR': LAN})
    assert resp.status_code == 200
    assert ('; Secure' in _session_set_cookie(resp)) is secure
    csrf = next(c for c in resp.headers.getlist('Set-Cookie') if c.startswith('minuspod_csrf='))
    assert ('; Secure' in csrf) is secure


def test_a_saved_address_change_takes_effect_on_the_next_response(client, db):
    db.set_setting('app_password', generate_password_hash(PW))
    db.set_setting('base_url', 'http://x.local')
    assert '; Secure' not in _session_set_cookie(
        client.post('/api/v1/auth/login', json={'password': PW}, environ_base={'REMOTE_ADDR': LAN}))
    db.set_setting('base_url', 'https://x.example.com')
    assert '; Secure' in _session_set_cookie(
        client.post('/api/v1/auth/login', json={'password': PW}, environ_base={'REMOTE_ADDR': LAN}))
