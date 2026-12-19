"""Mac app launcher Culvert routes: state for the menu and a reconnect request the leader serves."""
import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('app_culvert_test_', secret_key='app-culvert-test-secret')

import culvert_status_store as store
import database
from main_app import app, db as app_db
from tests.integration.openapi_conformance import assert_response_conforms

SECRET = 'launcher-secret-for-tests'
HEADER = {'X-MinusPod-Launcher-Secret': SECRET}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv('MINUSPOD_APP_LAUNCHER_SECRET', SECRET)
    prev = database.Database._instance
    database.Database._instance = app_db
    app_db.clear_setting(store.RECONNECT_SETTING)
    yield
    app_db.set_setting('culvert_enabled', 'false', is_default=False)
    app_db.clear_setting(store.RECONNECT_SETTING)
    database.Database._instance = prev


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def test_state_reports_off_when_culvert_is_disabled(client):
    resp = client.get('/api/v1/app/culvert', headers=HEADER)
    assert resp.get_json() == {'enabled': False, 'state': 'disabled'}
    assert_response_conforms('get', '/app/culvert', resp)


def test_state_reports_unknown_until_the_leader_publishes(client):
    app_db.set_setting('culvert_enabled', 'true', is_default=False)
    assert client.get('/api/v1/app/culvert', headers=HEADER).get_json() == {'enabled': True, 'state': 'unknown'}


def test_reconnect_is_not_requested_while_culvert_is_off(client):
    resp = client.post('/api/v1/app/culvert/reconnect', headers=HEADER)
    assert resp.get_json() == {'requested': False}
    assert not store.claim_reconnect(app_db)
    assert_response_conforms('post', '/app/culvert/reconnect', resp)


def test_reconnect_leaves_one_request_for_the_leader(client):
    app_db.set_setting('culvert_enabled', 'true', is_default=False)
    resp = client.post('/api/v1/app/culvert/reconnect', headers=HEADER)
    assert resp.get_json() == {'requested': True}
    assert_response_conforms('post', '/app/culvert/reconnect', resp, status=202)
    client.post('/api/v1/app/culvert/reconnect', headers=HEADER)
    assert store.claim_reconnect(app_db) is True
    assert store.claim_reconnect(app_db) is False


@pytest.mark.parametrize('method, path', [('get', '/api/v1/app/culvert'), ('post', '/api/v1/app/culvert/reconnect')])
def test_routes_are_launcher_only(client, monkeypatch, method, path):
    call = getattr(client, method)
    assert call(path).status_code == 403
    assert call(path, headers={'X-MinusPod-Launcher-Secret': 'wrong'}).status_code == 403
    assert call(path, headers=HEADER, environ_overrides={'REMOTE_ADDR': '192.0.2.50'}).status_code == 403
    monkeypatch.delenv('MINUSPOD_APP_LAUNCHER_SECRET')
    assert call(path, headers=HEADER).status_code == 404
