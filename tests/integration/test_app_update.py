"""Mac app launcher routes: the update notice and the processing count."""
from unittest.mock import patch

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('app_update_test_', secret_key='app-update-test-secret')

import database
from main_app import app, db as app_db
from tests.integration.openapi_conformance import assert_response_conforms

SECRET = 'launcher-secret-for-tests'
HEADER = {'X-MinusPod-Launcher-Secret': SECRET}
DMG = 'https://github.com/example/minuspod/releases/download/v9.9.9/MinusPod-9.9.9-arm64.dmg'


def release(assets):
    return {'tag_name': 'v9.9.9', 'prerelease': False, 'draft': False, 'published_at': '2026-07-22T20:00:00Z',
            'body': '', 'html_url': 'https://example.invalid/v9.9.9', 'assets': assets}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv('MINUSPOD_APP_LAUNCHER_SECRET', SECRET)
    prev = database.Database._instance
    database.Database._instance = app_db
    yield
    database.Database._instance = prev


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def test_update_notice_carries_the_dmg(client):
    asset = {'name': 'MinusPod-9.9.9-arm64.dmg', 'state': 'uploaded', 'browser_download_url': DMG}
    with patch('update_checker.get_releases', return_value=[release([asset])]):
        resp = client.get('/api/v1/app/update', headers=HEADER)
    assert resp.get_json() == {'updateAvailable': True, 'version': '9.9.9',
                               'releaseUrl': 'https://example.invalid/v9.9.9', 'macDownloadUrl': DMG}
    assert_response_conforms('get', '/app/update', resp)


def test_update_notice_waits_for_the_dmg(client):
    with patch('update_checker.get_releases', return_value=[release([])]):
        resp = client.get('/api/v1/app/update', headers=HEADER)
    assert resp.get_json() == {'updateAvailable': False, 'version': None, 'releaseUrl': None, 'macDownloadUrl': None}
    assert_response_conforms('get', '/app/update', resp)


def test_update_notice_fetch_failure_is_502(client):
    with patch('update_checker.get_releases', side_effect=ValueError('down')):
        assert client.get('/api/v1/app/update', headers=HEADER).status_code == 502


def test_system_updates_reports_the_dmg_under_the_mac_app(client):
    asset = {'name': 'MinusPod-9.9.9-arm64.dmg', 'state': 'uploaded', 'browser_download_url': DMG}
    with patch('update_checker.get_releases', return_value=[release([asset])]):
        resp = client.get('/api/v1/system/updates')
    assert resp.get_json()['macDownloadUrl'] == DMG
    assert_response_conforms('get', '/system/updates', resp)


def test_launcher_routes_need_no_session_when_a_password_is_set(client):
    app_db.set_setting('app_password', generate_password_hash('pw-for-update-tests', method='scrypt'))
    try:
        assert client.get('/api/v1/feeds').status_code == 401
        assert client.get('/api/v1/app/processing', headers=HEADER).status_code == 200
        assert client.get('/api/v1/app/processing').status_code == 403
    finally:
        app_db.set_setting('app_password', '')


def test_processing_count_is_zero_when_idle(client):
    resp = client.get('/api/v1/app/processing', headers=HEADER)
    assert resp.get_json() == {'count': 0}
    assert_response_conforms('get', '/app/processing', resp)


def test_processing_count_includes_status_jobs(client):
    job = type('Job', (), {'slug': 'example-podcast', 'episode_id': 'a1b2c3d4e5f6'})()
    status = type('Status', (), {'jobs': [job]})()
    with patch('api.app_pairing.get_status_service') as svc:
        svc.return_value.get_status.return_value = status
        assert client.get('/api/v1/app/processing', headers=HEADER).get_json() == {'count': 1}


@pytest.mark.parametrize('path', ['/api/v1/app/update', '/api/v1/app/processing'])
def test_launcher_secret_is_required(client, path):
    assert client.get(path).status_code == 403
    assert client.get(path, headers={'X-MinusPod-Launcher-Secret': 'wrong'}).status_code == 403


@pytest.mark.parametrize('path', ['/api/v1/app/update', '/api/v1/app/processing'])
def test_not_found_outside_the_mac_app(client, monkeypatch, path):
    monkeypatch.delenv('MINUSPOD_APP_LAUNCHER_SECRET')
    assert client.get(path, headers=HEADER).status_code == 404
