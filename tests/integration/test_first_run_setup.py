"""First-run setup: /auth/status setup fields and the setup-token lockout."""
from tests.app_bootstrap import bootstrap
_test_data_dir = bootstrap('first_run_setup_test_', secret_key='first-run-secret')
import pytest
from werkzeug.security import generate_password_hash

from api import limiter
from api.auth_state import ensure_generated_setup_token
from database import Database
from main_app import app

PW = 'correct-password-123456'
TOKEN = 'one-time-setup-token'
REMOTE = '93.184.216.34'
LAN = '192.168.1.20'


@pytest.fixture
def db(monkeypatch):
    d = Database()
    d.set_setting('app_password', '')
    d.clear_setting('generated_setup_token')
    d.record_auth_success('setup:' + REMOTE)
    app.config['TESTING'] = True
    limiter.enabled = False
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'true')
    monkeypatch.delenv('MINUSPOD_SETUP_TOKEN', raising=False)
    yield d
    limiter.enabled = True
    d.set_setting('app_password', '')


@pytest.fixture
def client(db):
    ensure_generated_setup_token(db)
    with app.test_client() as c:
        yield c


def _status(client, peer, headers=None):
    resp = client.get('/api/v1/auth/status', headers=headers or {}, environ_base={'REMOTE_ADDR': peer})
    assert resp.status_code == 200
    return resp.get_json()


def _put(client, peer, token=None, password=PW):
    headers = {'X-MinusPod-Setup-Token': token} if token is not None else {}
    return client.put('/api/v1/auth/password', json={'newPassword': password},
                      headers=headers, environ_base={'REMOTE_ADDR': peer})


def test_loopback_needs_nothing(client, monkeypatch):
    monkeypatch.setattr('api.auth_state.running_in_container', lambda: False)
    assert _status(client, '127.0.0.1') == {
        'passwordSet': False, 'authenticated': False, 'setupRequired': True, 'setupAccess': 'none',
        'setupTokenSource': 'generated', 'setupLogLocation': 'console', 'setupComplete': None}


def test_remote_with_token_configured_needs_a_token(client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    body = _status(client, REMOTE)
    assert (body['setupRequired'], body['setupAccess']) == (True, 'token')
    assert TOKEN not in str(body)


def test_remote_without_env_token_gets_a_generated_one(client):
    body = _status(client, REMOTE)
    assert (body['setupRequired'], body['setupAccess'], body['setupTokenSource']) == (True, 'token', 'generated')


def test_forwarded_loopback_is_still_remote(client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    assert _status(client, '127.0.0.1', {'X-Forwarded-For': REMOTE})['setupAccess'] == 'token'


def test_gate_off_reports_no_setup(client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'false')
    body = _status(client, REMOTE)
    assert (body['setupRequired'], body['setupAccess'], body['authenticated']) == (False, 'none', True)


def test_password_set_discloses_nothing(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    db.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    body = _status(client, REMOTE)
    assert (body['passwordSet'], body['setupRequired'], body['setupAccess']) == (True, False, None)


def test_correct_token_sets_the_password(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    resp = _put(client, REMOTE, TOKEN)
    assert resp.status_code == 200
    assert db.get_setting('app_password')


def test_wrong_or_missing_token_is_refused(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    assert _put(client, REMOTE, 'nope').status_code == 403
    assert _put(client, REMOTE).status_code == 403
    assert not db.get_setting('app_password')


def test_no_token_configured_refuses_remote(client, db):
    assert _put(client, REMOTE, 'anything').status_code == 403
    assert not db.get_setting('app_password')


def test_wrong_tokens_lock_out_a_public_ip(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    for _ in range(5):
        assert _put(client, REMOTE, 'nope').status_code == 403
    locked = _put(client, REMOTE, TOKEN)
    assert locked.status_code == 429
    assert locked.get_json()['retryAfterSeconds'] > 0
    assert not db.get_setting('app_password')


def test_lockout_does_not_touch_login_key_or_private_peers(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    for _ in range(6):
        assert _put(client, LAN, 'nope').status_code == 403
    assert _put(client, LAN, TOKEN).status_code == 200


def test_success_clears_failures(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    for _ in range(4):
        _put(client, REMOTE, 'nope')
    assert _put(client, REMOTE, TOKEN, password='short').status_code == 400
    assert not db.check_lockout('setup:' + REMOTE)
    for _ in range(4):
        assert _put(client, REMOTE, 'nope').status_code == 403


def test_setup_access_reported_when_auth_not_required(client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'false')
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    body = _status(client, REMOTE)
    assert (body['setupRequired'], body['setupAccess']) == (False, 'token')
    assert _status(client, '127.0.0.1')['setupAccess'] == 'none'


def test_setup_gate_applies_when_auth_not_required(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'false')
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    assert _put(client, REMOTE, 'nope').status_code == 403
    assert _put(client, REMOTE, TOKEN).status_code == 200


def test_limiter_ignores_hook_rejections_and_counts_requests_reaching_the_view(client, db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', TOKEN)
    limiter.enabled = True
    limiter.reset()
    assert [_put(client, LAN, 'nope').status_code for _ in range(5)] == [403] * 5
    codes = [_put(client, LAN, TOKEN, password='short').status_code for _ in range(4)]
    assert codes == [400, 400, 400, 429]


def _status_host(client, peer, host, headers=None):
    return client.get('/api/v1/auth/status', headers=dict(headers or {}), base_url=f'http://{host}',
                      environ_base={'REMOTE_ADDR': peer}).get_json()['setupAccess']


@pytest.mark.parametrize('host', ['localhost', 'localhost:8000', '127.0.0.1', '127.0.0.1:8000', '[::1]', '[::1]:8000'])
def test_loopback_host_forms_need_no_token(client, host):
    assert _status_host(client, '127.0.0.1', host) == 'none'


@pytest.mark.parametrize('host', ['example.com', 'example.com:8000', '203.0.113.5', 'localhost.example.com', '192.168.1.20:8000'])
def test_non_local_host_needs_a_token_even_from_loopback(client, host):
    assert _status_host(client, '127.0.0.1', host) == 'token'


@pytest.mark.parametrize('header', ['X-Forwarded-Proto', 'X-Forwarded-Host', 'X-Forwarded-Port', 'X-Real-IP', 'Via', 'Forwarded'])
def test_any_proxy_marker_header_needs_a_token(client, header):
    assert _status_host(client, '127.0.0.1', 'localhost', {header: 'x'}) == 'token'


def test_private_peer_needs_a_local_host(client):
    assert _status_host(client, '172.18.0.1', 'localhost:8000') == 'none'
    assert _status_host(client, '172.18.0.1', 'nas.example.com:8000') == 'token'
    assert _status_host(client, '172.18.0.1', '192.168.1.20:8000') == 'token'


def test_macos_launcher_host_can_set_the_password(client):
    resp = client.put('/api/v1/auth/password', json={'newPassword': PW}, base_url='http://127.0.0.1:8000',
                      environ_base={'REMOTE_ADDR': '127.0.0.1'})
    assert resp.status_code != 403
