"""patternServer on GET /system/status and GET /status."""
import pytest

import community_hold
import community_status
from api import get_database
from tests.integration.openapi_conformance import assert_response_conforms

FUTURE = '2099-01-01T00:00:00Z'
KEYS = ('community_consent', 'community_server_hold_until', 'community_server_hold_since',
        'community_server_reachable')


@pytest.fixture
def db(app_client):
    database = get_database()

    def reset():
        for key in KEYS:
            database.clear_setting(key)
        community_status.reset_cache()

    reset()
    yield database
    reset()


def test_system_status_block_is_null_before_consent_and_filled_after(app_client, db):
    resp = app_client.get('/api/v1/system/status')
    assert resp.get_json()['patternServer'] is None
    assert_response_conforms('get', '/system/status', resp)
    db.set_setting('community_consent', 'receive', is_default=False)
    community_hold.record_hold(db, FUTURE)
    community_status.reset_cache()
    resp = app_client.get('/api/v1/system/status')
    block = resp.get_json()['patternServer']
    assert block['mode'] == 'receive' and block['holdUntil'] == FUTURE and block['outboxCount'] == 0
    assert_response_conforms('get', '/system/status', resp)


def test_status_carries_only_the_hold_summary_and_never_pauses_the_queue(app_client, db):
    assert app_client.get('/api/v1/status').get_json()['patternServer'] is None
    db.set_setting('community_consent', 'contribute', is_default=False)
    community_hold.record_hold(db, FUTURE)
    community_status.reset_cache()
    resp = app_client.get('/api/v1/status')
    body = resp.get_json()
    assert set(body['patternServer']) == {'holdUntil', 'holdSince'} and body['patternServer']['holdUntil'] == FUTURE
    assert body['hold']['queuePaused'] is False and body['hold']['holdUntil'] is None
    assert_response_conforms('get', '/status', resp)
