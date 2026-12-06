"""Sync now, sync status and Remove all."""
import threading

import pytest

import community_sync_engine as engine
from api import get_database
from tests.integration.fingerprint_helpers import csrf
from tests.integration.openapi_conformance import assert_response_conforms

SYNC = '/api/v1/community-patterns/sync'
STATUS = '/api/v1/community-patterns/sync-status'
ALL = '/api/v1/community-patterns/all'
KEYS = ('community_consent', 'community_sync_cursor', 'community_sync_full_pending', 'community_sync_slot',
        'community_sync_last_success_at', 'community_sync_retry_at')


@pytest.fixture
def db(app_client):
    database = get_database()

    def reset():
        for key in KEYS:
            database.clear_setting(key)
        database.delete_all_community_patterns()

    reset()
    yield database
    reset()


def post(client, url=SYNC, body=None):
    return client.post(url, json=body if body is not None else {}, headers=csrf(client))


@pytest.fixture
def blocked_sync(monkeypatch):
    """Replaces the sync body with one that waits, so a sync reads as running."""
    gate = threading.Event()
    calls = []

    def fake(db, *, client=None, full=False):
        calls.append(full)
        gate.wait(10)
        return {}

    monkeypatch.setattr(engine, 'sync_now', fake)
    yield gate, calls
    gate.set()
    for thread in threading.enumerate():
        if thread.name == 'adsieve-sync':
            thread.join(timeout=10)


@pytest.mark.real_background('adsieve_sync')
def test_sync_now_202_then_409_while_running(app_client, db, blocked_sync):
    gate, calls = blocked_sync
    db.set_setting('community_consent', 'receive', is_default=False)
    first = post(app_client, body={'full': True})
    assert first.status_code == 202 and first.get_json() == {'started': True}
    assert_response_conforms('post', '/community-patterns/sync', first, 202)
    status = app_client.get(STATUS)
    assert status.get_json()['running'] is True
    assert_response_conforms('get', '/community-patterns/sync-status', status)
    second = post(app_client)
    assert second.status_code == 409 and second.get_json()['code'] == 'sync_in_progress'
    gate.set()
    for thread in threading.enumerate():
        if thread.name == 'adsieve-sync':
            thread.join(timeout=10)
    assert calls == [True] and app_client.get(STATUS).get_json()['running'] is False


@pytest.mark.parametrize('consent', [None, 'neither'])
def test_sync_now_without_consent_409(app_client, db, blocked_sync, consent):
    if consent:
        db.set_setting('community_consent', consent, is_default=False)
    resp = post(app_client)
    assert resp.status_code == 409 and resp.get_json()['code'] == 'consent_required'
    assert blocked_sync[1] == []


def test_sync_now_rejects_a_non_boolean_full(app_client, db, blocked_sync):
    db.set_setting('community_consent', 'receive', is_default=False)
    assert post(app_client, body={'full': 'yes'}).status_code == 400 and blocked_sync[1] == []


def test_sync_status_matches_the_settings_object_plus_running(app_client, db):
    settings = app_client.get('/api/v1/settings/community-sync').get_json()
    status = app_client.get(STATUS).get_json()
    assert status == {**settings, 'running': False}


def test_remove_all_resets_cursor_when_receiving(app_client, db):
    db.set_setting('community_consent', 'receive', is_default=False)
    db.set_setting('community_sync_slot', '100', is_default=False)
    db.set_setting('community_sync_cursor', '44', is_default=False)
    db.set_setting('community_sync_last_success_at', '2026-12-01T00:00:00Z', is_default=False)
    resp = app_client.delete(ALL, json={'confirm': True}, headers=csrf(app_client))
    body = resp.get_json()
    assert resp.status_code == 200 and body['comesBack'] is True and body['nextSyncAt']
    assert_response_conforms('delete', '/community-patterns/all', resp)
    assert db.get_setting('community_sync_cursor') == '0' and db.get_setting('community_sync_full_pending') == '1'


def test_remove_all_leaves_cursor_when_off(app_client, db):
    db.set_setting('community_sync_cursor', '44', is_default=False)
    resp = app_client.delete(ALL, json={'confirm': True}, headers=csrf(app_client))
    body = resp.get_json()
    assert resp.status_code == 200 and body['comesBack'] is False and body['nextSyncAt'] is None
    assert db.get_setting('community_sync_cursor') == '44' and db.get_setting('community_sync_full_pending') is None


def test_remove_all_still_needs_confirm(app_client, db):
    assert app_client.delete(ALL, json={}, headers=csrf(app_client)).status_code == 400
