"""Client sync sessions: round trip between devices, idempotency, whole-request rejection."""
import time

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('listening_sessions_', secret_key='listening-sessions-secret', passphrase='listening-sessions-passphrase')

import database
from api import limiter
from main_app import app

NOW = int(time.time() * 1000)
SLUG = 'sessions-example'
EPISODE = 'a1b2c3d4e5f6'
SYNC = '/api/v1/client/listening/sync'
SESSION_A = '0b7c1a52-3f0e-4d6e-9c1a-5a8e2f4d7b10'
SESSION_B = '5d2e9f3c-8a41-4b7d-b2a6-1c3e7f9a0d22'
PW = 'correct-password-123456'


def clean(conn):
    for table in ('listening_session_parts', 'listening_sessions', 'listening_rolled_ids', 'listening_rollups',
                  'listening_statistics'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute('DELETE FROM listening_totals')
    conn.execute("DELETE FROM settings WHERE key = 'client_sessions_per_profile'")
    conn.commit()


@pytest.fixture
def db():
    d = database.Database()
    conn = d.get_connection()
    conn.execute("DELETE FROM api_tokens")
    conn.execute("DELETE FROM device_tokens")
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    d.set_setting('app_password', generate_password_hash(PW, method='scrypt'))
    if not d.get_podcast_by_slug(SLUG):
        d.create_podcast(SLUG, 'https://example.com/sessions.xml', 'Sessions Example')
        d.upsert_episode(SLUG, EPISODE, title='First episode')
    limiter.enabled = False
    clean(conn)
    yield d
    clean(conn)
    conn.execute('DELETE FROM listening_progress')
    limiter.enabled = True
    d.set_setting('app_password', '')
    conn.execute("DELETE FROM api_tokens")
    conn.execute("DELETE FROM device_tokens")
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()
    d.delete_podcast(SLUG)


@pytest.fixture
def device(db):
    issued = {}

    def headers(device_id='phone'):
        if device_id not in issued:
            token = issue_device(db, db.first_profile_id(), device_id, name=f'Device {device_id}',
                                 app_id='app.example.player')['token']
            issued[device_id] = {'Authorization': f'Bearer {token}'}
        return issued[device_id]

    return headers


def listened(session_id=SESSION_A, **extra):
    return {'sessionId': session_id, 'slug': SLUG, 'episodeId': EPISODE, 'startedAt': NOW, 'utcOffsetMinutes': -300,
            'wallSeconds': 120, 'fromPositionSeconds': 0, 'toPositionSeconds': 180, 'endReason': 'paused', **extra}


def post(device, device_id='phone', **fields):
    body = {'deviceId': device_id, 'clientTime': NOW, **fields}
    return app.test_client().post(SYNC, json=body, headers=device(device_id))


def test_sessions_round_trip_between_two_devices(db, device):
    first = post(device, sessions={'cursor': 0, 'sessions': [listened(skippedSeconds=4)]})
    assert first.status_code == 200
    assert_response_conforms('post', '/client/listening/sync', first)
    assert first.get_json()['sessions']['sessions'] == []
    second = post(device, 'tablet', sessions={'cursor': 0})
    assert_response_conforms('post', '/client/listening/sync', second)
    page = second.get_json()['sessions']
    assert [s['sessionId'] for s in page['sessions']] == [SESSION_A] and page['hasMore'] is False
    assert page['sessions'][0]['skippedSeconds'] == 4 and page['sessions'][0]['showTitle'] == 'Sessions Example'
    again = post(device, 'tablet', sessions={'cursor': page['cursor']}).get_json()['sessions']
    assert again['sessions'] == [] and again['cursor'] == page['cursor']
    post(device, sessions={'cursor': 0, 'sessions': [listened(SESSION_B)]})
    newer = post(device, 'tablet', sessions={'cursor': page['cursor']}).get_json()['sessions']
    assert [s['sessionId'] for s in newer['sessions']] == [SESSION_B]


def test_the_same_session_sent_twice_is_stored_once(db, device):
    for _ in range(2):
        assert post(device, sessions={'sessions': [listened()]}).status_code == 200
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_sessions').fetchone()[0] == 1


def test_sessions_are_absent_when_not_sent(db, device):
    post(device, sessions={'sessions': [listened()]})
    reply = post(device, 'tablet')
    assert reply.status_code == 200 and 'sessions' not in reply.get_json()


def test_a_bad_progress_entry_rejects_the_whole_request_with_its_sessions(db, device):
    bad = {'slug': SLUG, 'episodeId': EPISODE, 'positionSeconds': -1, 'played': False, 'changedAt': NOW}
    reply = post(device, progress=[bad], sessions={'sessions': [listened()]})
    assert reply.status_code == 400
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_sessions').fetchone()[0] == 0


def test_a_bad_session_is_a_400_naming_its_index(device):
    reply = post(device, sessions={'sessions': [listened(), listened(SESSION_B, wallSeconds=-1)]})
    assert reply.status_code == 400 and 'sessions[1]' in reply.get_json()['error']
