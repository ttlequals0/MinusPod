"""Authenticated cookies are revoked when the shared password changes, and by Log out."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.app_bootstrap import bootstrap


_test_data_dir = bootstrap('session_revocation_test_', secret_key='session-revocation-secret')

import api.status as status_mod
import database
from api import limiter
from api.auth_state import ensure_generated_setup_token
from database.api_tokens import hash_token
from main_app import app


PASSWORD = 'OriginalPassword123!'
NEW_PASSWORD = 'ReplacementPassword123!'


@pytest.fixture(autouse=True)
def auth_state():
    from werkzeug.security import generate_password_hash

    db = database.Database()
    db.set_setting('app_password', generate_password_hash(PASSWORD, method='scrypt'))
    db.set_setting('auth_session_generation', '0')
    app.config['TESTING'] = True
    limiter.enabled = False
    limiter.reset()
    try:
        yield
    finally:
        limiter.enabled = True


def _login(client, password=PASSWORD):
    response = client.post('/api/v1/auth/login', json={'password': password})
    assert response.status_code == 200


def _csrf(client):
    client.get('/api/v1/auth/status')
    return client.get_cookie('minuspod_csrf').value


def test_password_change_revokes_other_authenticated_cookie():
    first = app.test_client()
    second = app.test_client()
    _login(first)
    _login(second)

    response = first.put(
        '/api/v1/auth/password',
        json={'currentPassword': PASSWORD, 'newPassword': NEW_PASSWORD},
        headers={'X-CSRF-Token': _csrf(first)},
    )

    assert response.status_code == 200
    assert first.get('/api/v1/feeds').status_code == 200
    assert second.get('/api/v1/feeds').status_code == 401


def test_legacy_boolean_only_cookie_is_rejected():
    client = app.test_client()
    with client.session_transaction() as session:
        session['authenticated'] = True

    response = client.get('/api/v1/feeds')

    assert response.status_code == 401


def test_required_auth_blocks_remote_passwordless_api(monkeypatch):
    db = database.Database()
    db.set_setting('app_password', '')
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'true')
    client = app.test_client()

    blocked = client.put(
        '/api/v1/auth/password',
        json={'newPassword': NEW_PASSWORD},
        environ_base={'REMOTE_ADDR': '93.184.216.34'},
    )

    assert blocked.status_code == 403
    assert db.get_setting('app_password') == ''


def test_setup_token_allows_remote_first_password(monkeypatch):
    db = database.Database()
    db.set_setting('app_password', '')
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'true')
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', 'one-time-setup-token')
    client = app.test_client()

    response = client.put(
        '/api/v1/auth/password',
        json={'newPassword': NEW_PASSWORD},
        headers={'X-MinusPod-Setup-Token': 'one-time-setup-token'},
        environ_base={'REMOTE_ADDR': '93.184.216.34'},
    )

    assert response.status_code == 200


@pytest.mark.parametrize('required', [None, 'true'])
@pytest.mark.parametrize('peer, header, status', [
    ('127.0.0.1', None, 200),
    ('172.21.0.1', None, 403),
    ('172.21.0.1', 'tok-123', 200),
    ('93.184.216.34', None, 403),
    ('93.184.216.34', 'tok-123', 200),
    ('93.184.216.34', 'wrong', 403),
])
def test_setup_token_is_required_for_non_loopback_peers(monkeypatch, required, peer, header, status):
    db = database.Database()
    db.set_setting('app_password', '')
    if required:
        monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', required)
    else:
        monkeypatch.delenv('MINUSPOD_REQUIRE_AUTH', raising=False)
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', 'tok-123')
    headers = {'X-MinusPod-Setup-Token': header} if header else {}

    response = app.test_client().put(
        '/api/v1/auth/password', json={'newPassword': NEW_PASSWORD},
        headers=headers, environ_base={'REMOTE_ADDR': peer})

    assert response.status_code == status


def test_setup_stays_open_without_token_or_required_auth(monkeypatch):
    db = database.Database()
    db.set_setting('app_password', '')
    monkeypatch.delenv('MINUSPOD_REQUIRE_AUTH', raising=False)
    monkeypatch.delenv('MINUSPOD_SETUP_TOKEN', raising=False)

    response = app.test_client().put(
        '/api/v1/auth/password', json={'newPassword': NEW_PASSWORD},
        environ_base={'REMOTE_ADDR': '172.21.0.1'})

    assert response.status_code == 200


def test_required_auth_reports_passwordless_instance_as_locked(monkeypatch):
    db = database.Database()
    db.set_setting('app_password', '')
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'true')
    monkeypatch.setattr('api.auth_state.running_in_container', lambda: False)
    ensure_generated_setup_token(db)
    client = app.test_client()

    status = client.get('/api/v1/auth/status').get_json()

    assert status == {'passwordSet': False, 'authenticated': False,
                      'setupRequired': True, 'setupAccess': 'none',
                      'setupTokenSource': 'generated', 'setupLogLocation': 'console',
                      'setupComplete': None}
    assert client.post('/api/v1/auth/login', json={'password': ''}).status_code == 503


def test_required_auth_passwordless_stream_fails_closed(monkeypatch):
    db = database.Database()
    db.set_setting('app_password', '')
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'true')
    client = app.test_client()

    response = client.get('/api/v1/status/stream', buffered=False)

    assert b'event: auth-failed' in next(response.response)


def test_setup_token_rejects_non_ascii_without_server_error(monkeypatch):
    db = database.Database()
    db.set_setting('app_password', '')
    monkeypatch.setenv('MINUSPOD_REQUIRE_AUTH', 'true')
    monkeypatch.setenv('MINUSPOD_SETUP_TOKEN', 'ascii-token')
    client = app.test_client()

    response = client.put(
        '/api/v1/auth/password',
        json={'newPassword': NEW_PASSWORD},
        headers={'X-MinusPod-Setup-Token': 'snowman-\u2603'},
        environ_base={'REMOTE_ADDR': '93.184.216.34'},
    )

    assert response.status_code == 403


def _cookie_names(response):
    return {h.split('=', 1)[0] for h in response.headers.getlist('Set-Cookie')}


def test_cookieless_navigation_does_not_replace_the_session():
    # A cross-site navigation drops the SameSite=Strict cookie; the reply must not mint a new one.
    operator = app.test_client()
    _login(operator)
    stranger = app.test_client()

    nav = stranger.get('/ui/feeds/example-podcast/episodes/a1b2c3d4e5f6')

    assert 'session' not in _cookie_names(nav)
    assert operator.get('/api/v1/auth/status').get_json()['authenticated'] is True


def test_login_sets_csrf_cookie_and_mutation_passes():
    client = app.test_client()
    response = client.post('/api/v1/auth/login', json={'password': PASSWORD})
    assert {'session', 'minuspod_csrf'} <= _cookie_names(response)

    token = client.get_cookie('minuspod_csrf').value
    ok = client.post('/api/v1/feeds', json={'sourceUrl': 'not-a-url'}, headers={'X-CSRF-Token': token})
    assert ok.status_code != 403
    bad = client.post('/api/v1/feeds', json={'sourceUrl': 'not-a-url'})
    assert bad.status_code == 403


def test_logout_does_not_mint_an_anonymous_session():
    client = app.test_client()
    _login(client)
    token = client.get_cookie('minuspod_csrf').value

    response = client.post('/api/v1/auth/logout', headers={'X-CSRF-Token': token})

    assert response.status_code == 200
    cookies = response.headers.getlist('Set-Cookie')
    assert not any(c.startswith('session=') and not c.startswith('session=;') for c in cookies)
    assert client.get('/api/v1/auth/status').get_json()['authenticated'] is False


def _log_out(client):
    assert client.post('/api/v1/auth/logout', headers={'X-CSRF-Token': _csrf(client)}).status_code == 200


def _change_password(client, to=NEW_PASSWORD):
    assert client.put('/api/v1/auth/password', json={'currentPassword': PASSWORD, 'newPassword': to},
                      headers={'X-CSRF-Token': _csrf(client)}).status_code == 200


def test_logout_ends_the_session_even_if_its_cookie_comes_back():
    # The response to an earlier request can arrive after Log out and set the cookie again.
    client = app.test_client()
    _login(client)
    client.get('/api/v1/feeds')
    cookie = client.get_cookie('session').value

    _log_out(client)
    client.set_cookie('session', cookie)

    assert client.get('/api/v1/feeds').status_code == 401
    assert client.get_cookie('session') is None


def test_logout_leaves_other_browsers_signed_in():
    here, elsewhere = app.test_client(), app.test_client()
    _login(here)
    _login(elsewhere)

    _log_out(here)

    assert elsewhere.get('/api/v1/feeds').status_code == 200


@pytest.mark.parametrize('end_session', [_log_out, _change_password])
def test_response_leaves_the_cookies_alone_when_its_session_ended_meanwhile(monkeypatch, end_session):
    # The browser may hold a newer session by then, which the old cookies would replace.
    client, earlier = app.test_client(), app.test_client()
    _login(client)
    earlier.set_cookie('session', client.get_cookie('session').value)
    real = app.view_functions['api.get_status']

    def slow():
        # On another thread, because a nested request would share this one's g.
        with ThreadPoolExecutor(1) as pool:
            pool.submit(end_session, client).result()
        return real()

    monkeypatch.setitem(app.view_functions, 'api.get_status', slow)
    response = earlier.get('/api/v1/status')

    assert response.status_code == 200
    assert _cookie_names(response) == set()


def test_session_keeps_its_cookies_after_the_password_was_removed_elsewhere():
    # Without a password, a session from before the change is still accepted, and needs its CSRF token to change anything.
    here, elsewhere = app.test_client(), app.test_client()
    _login(here)
    _login(elsewhere)

    _change_password(elsewhere, to='')

    assert _cookie_names(here.get('/api/v1/feeds')) == {'session', 'minuspod_csrf'}


def test_the_check_for_an_ended_session_runs_once_per_response(monkeypatch):
    client = app.test_client()
    _login(client)
    checks = []
    real = database.Database.session_ended
    monkeypatch.setattr(database.Database, 'session_ended', lambda *args: (checks.append(1), real(*args))[1])

    assert _cookie_names(client.get('/api/v1/feeds')) == {'session', 'minuspod_csrf'}

    assert len(checks) == 1


def _locked(*_args):
    raise sqlite3.OperationalError('database is locked')


def test_a_failing_check_for_an_ended_session_keeps_the_response(monkeypatch):
    client = app.test_client()
    _login(client)
    monkeypatch.setattr(database.Database, 'session_ended', _locked)

    response = client.get('/api/v1/feeds')

    assert response.status_code == 200
    assert _cookie_names(response) == set()


def test_sign_in_sets_its_cookies_without_checking_for_an_ended_session(monkeypatch):
    monkeypatch.setattr(database.Database, 'session_ended', _locked)

    response = app.test_client().post('/api/v1/auth/login', json={'password': PASSWORD})

    assert response.status_code == 200
    assert _cookie_names(response) == {'session', 'minuspod_csrf'}


@pytest.mark.parametrize('stored', [None, ''])
def test_a_missing_or_invalid_generation_counts_as_0_for_an_ended_session(stored):
    # As in current_generation, or a session could be accepted and then lose its cookies.
    db = database.Database()
    if stored is None:
        conn = db.get_connection()
        conn.execute("DELETE FROM settings WHERE key = 'auth_session_generation'")
        conn.commit()
    else:
        db.set_setting('auth_session_generation', stored)

    assert [db.session_ended(generation, None) for generation in (0, 1, None)] == [False, True, True]


def test_status_stream_ends_when_its_session_logs_out(monkeypatch):
    monkeypatch.setattr(status_mod, 'status_payload', lambda: {'revision': 1})
    monkeypatch.setattr(status_mod.time, 'sleep', lambda _s: None)
    client = app.test_client()
    _login(client)
    chunks = iter(client.get('/api/v1/status/stream', buffered=False).response)
    assert next(chunks).startswith(b'data:')

    _log_out(client)

    assert next(chunks).startswith(b'event: auth-failed')


def test_logout_deletes_the_cookie_even_if_the_database_is_locked(monkeypatch):
    client = app.test_client()
    _login(client)
    headers = {'X-CSRF-Token': _csrf(client)}
    monkeypatch.setattr(database.Database, 'record_signed_out_session', _locked)
    monkeypatch.setitem(app.config, 'PROPAGATE_EXCEPTIONS', False)

    assert client.post('/api/v1/auth/logout', headers=headers).status_code == 500
    assert client.get_cookie('session') is None


def _signed_out_sessions():
    return {r[0] for r in database.Database().get_connection().execute("SELECT session_hash FROM signed_out_sessions")}


def test_logout_records_only_the_hash_of_a_live_session():
    # Anyone who can reach the server can call the route, so nothing else may fill the table.
    before = _signed_out_sessions()
    stranger = app.test_client()
    stranger.set_cookie('session', 'forged')
    assert stranger.post('/api/v1/auth/logout').status_code == 200
    assert _signed_out_sessions() == before

    client = app.test_client()
    _login(client)
    token = _csrf(client)
    _log_out(client)
    assert _signed_out_sessions() - before == {hash_token(token)}


def test_existing_databases_gain_the_signed_out_sessions_table_on_upgrade():
    db = database.Database()
    conn = db.get_connection()
    conn.execute("DROP TABLE signed_out_sessions")
    db._create_new_tables_only(conn)
    assert _signed_out_sessions() == set()
