"""Client sync sessions: round trip between devices, idempotency, whole-request rejection."""
import time

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('listening_sessions_', secret_key='listening-sessions-secret', passphrase='listening-sessions-passphrase')

import database
import session_archive
import listening_sync
from api import limiter
from main_app import app

NOW = int(time.time() * 1000)
SLUG = 'sessions-example'
EPISODE = 'a1b2c3d4e5f6'
SYNC = '/api/v1/client/listening/sync'
SESSION_A = '0b7c1a52-3f0e-4d6e-9c1a-5a8e2f4d7b10'
SESSION_B = '5d2e9f3c-8a41-4b7d-b2a6-1c3e7f9a0d22'
PW = 'correct-password-123456'


def clean(conn, db=None):
    for table in ('listening_session_parts', 'listening_sessions', 'listening_rolled_ids', 'listening_rollups',
                  'listening_statistics'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute('DELETE FROM listening_totals')
    conn.execute("DELETE FROM settings WHERE key IN ('client_sessions_per_profile', 'client_session_archive_bytes_per_profile')")
    conn.commit()
    if db is not None:
        session_archive.remove_archive(db.data_dir, db.first_profile_id())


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
    clean(conn, d)
    yield d
    clean(conn, d)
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


def fill(db, count, start=0):
    sessions = [{**listened(f'00000000-0000-4000-8000-{n:012d}', startedAt=1_700_000_000_000 + n * 60_000),
                 'showKey': '9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d', 'showTitle': None, 'episodeTitle': None,
                 'mediaVersion': None, 'audio': 'clean', 'speed': 1.0, 'trimSavedSeconds': 0.0,
                 'skippedSeconds': 0.0, 'originalFromPositionSeconds': None, 'originalToPositionSeconds': None}
                for n in range(start, start + count)]
    with db.transaction(immediate=True) as conn:
        for chunk in range(0, count, 500):
            db.listening_add_sessions(conn, sessions[chunk:chunk + 500], profile_id=db.first_profile_id(),
                                      device_id='seed')


def totals(db):
    row = db.get_connection().execute(
        "SELECT (SELECT COALESCE(SUM(listened_ms), 0) FROM listening_session_parts) + "
        "(SELECT COALESCE(SUM(listened_ms), 0) FROM listening_rollups), "
        "(SELECT COALESCE(SUM(sessions), 0) FROM listening_session_parts) + "
        "(SELECT COALESCE(SUM(sessions), 0) FROM listening_rollups)").fetchone()
    return tuple(row)


def test_sync_over_the_cap_stores_and_rolls(db, device):
    db.set_setting('client_sessions_per_profile', '10000')
    fill(db, 10_000)
    assert post(device, sessions={'sessions': []}).status_code == 200
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_sessions').fetchone()[0] == 10_000
    before = totals(db)
    reply = post(device, sessions={'sessions': [listened(f'10000000-0000-4000-8000-{n:012d}') for n in range(500)]},
                 progress=[{'slug': SLUG, 'episodeId': EPISODE, 'positionSeconds': 33.0, 'played': False,
                            'changedAt': NOW}])
    assert reply.status_code == 200
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_sessions').fetchone()[0] == 9_000
    assert totals(db) == (before[0] + 500 * 120_000, before[1] + 500)
    assert db.get_listening_progress(SLUG, EPISODE, profile_id=db.first_profile_id())['positionSeconds'] == 33.0


def test_lowered_limit_stops_new_sessions_and_lists_them(db, device):
    db.set_setting('client_sessions_per_profile', '10000')
    fill(db, 10_000 + listening_sync.MAX_ITEMS + 1)
    progress = [{'slug': SLUG, 'episodeId': EPISODE, 'positionSeconds': 33.0, 'played': False, 'changedAt': NOW}]
    reply = post(device, progress=progress, sessions={'sessions': [listened('20000000-0000-4000-8000-000000000001')]})
    assert reply.status_code == 200 and reply.get_json()['statisticsRejected'] == {'sessions': [0]}
    assert_response_conforms('post', '/client/listening/sync', reply)
    conn = db.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM listening_sessions').fetchone()[0] == 9_000  # the roll after the request
    assert conn.execute("SELECT COUNT(*) FROM listening_sessions WHERE session_id = '20000000-0000-4000-8000-000000000001'"
                        ).fetchone()[0] == 0
    assert db.get_listening_progress(SLUG, EPISODE, profile_id=db.first_profile_id())['positionSeconds'] == 33.0


MIB = 1024 * 1024
ARCHIVE_LIMIT = 16 * MIB


def pad_archive(db, size, name='sessions-1-1-aaaaaaaa.json'):
    folder = session_archive.archive_dir(db.data_dir, db.first_profile_id())
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / name, 'wb') as handle:
        handle.truncate(size)


def admin(db):
    client = app.test_client()
    assert client.post('/api/v1/auth/login', json={'password': PW}).status_code == 200
    client.csrf = {'X-CSRF-Token': client.get_cookie('minuspod_csrf').value}
    return client


def stored(db):
    return db.get_connection().execute('SELECT COUNT(*) FROM listening_sessions').fetchone()[0]


def test_at_the_archive_size_limit_sessions_are_refused_and_listed_and_progress_is_saved(db, device):
    db.set_setting('client_session_archive_bytes_per_profile', str(ARCHIVE_LIMIT))
    pad_archive(db, ARCHIVE_LIMIT)
    post(device, sessions={'sessions': [listened(SESSION_A)]})
    assert stored(db) == 0
    progress = [{'slug': SLUG, 'episodeId': EPISODE, 'positionSeconds': 33.0, 'played': False, 'changedAt': NOW}]
    reply = post(device, progress=progress, sessions={'sessions': [listened(SESSION_A), listened(SESSION_B)]})
    assert reply.status_code == 200 and reply.get_json()['statisticsRejected'] == {'sessions': [0, 1]}
    assert_response_conforms('post', '/client/listening/sync', reply)
    assert stored(db) == 0 and count_rolled(db) == 0
    assert db.get_listening_progress(SLUG, EPISODE, profile_id=db.first_profile_id())['positionSeconds'] == 33.0
    assert (session_archive.archive_dir(db.data_dir, db.first_profile_id()) / 'sessions-1-1-aaaaaaaa.json').exists()


def count_rolled(db):
    return db.get_connection().execute('SELECT COUNT(*) FROM listening_rolled_ids').fetchone()[0]


def test_below_the_archive_size_limit_sessions_are_stored(db, device):
    db.set_setting('client_session_archive_bytes_per_profile', str(ARCHIVE_LIMIT))
    pad_archive(db, ARCHIVE_LIMIT - 1)
    reply = post(device, sessions={'sessions': [listened(SESSION_A)]})
    assert reply.status_code == 200 and 'statisticsRejected' not in reply.get_json() and stored(db) == 1


def test_a_known_session_is_ignored_not_listed_at_the_archive_limit(db, device):
    post(device, sessions={'sessions': [listened(SESSION_A)]})
    db.set_setting('client_session_archive_bytes_per_profile', str(ARCHIVE_LIMIT))
    pad_archive(db, ARCHIVE_LIMIT)
    reply = post(device, sessions={'sessions': [listened(SESSION_A), listened(SESSION_B)]})
    assert reply.get_json()['statisticsRejected'] == {'sessions': [1]} and stored(db) == 1
    with db.transaction(immediate=True) as conn:
        conn.execute('INSERT INTO listening_rolled_ids (profile_id, session_id) VALUES (?, ?)',
                     (db.first_profile_id(), SESSION_B))
    reply = post(device, sessions={'sessions': [listened(SESSION_B)]})
    assert 'statisticsRejected' not in reply.get_json()


def test_raising_the_limit_through_the_admin_route_accepts_sessions_again(db, device):
    client = admin(db)
    assert client.put('/api/v1/settings/client', json={'limits': {'sessionArchiveBytesPerProfile': ARCHIVE_LIMIT}},
                      headers=client.csrf).status_code == 200
    pad_archive(db, ARCHIVE_LIMIT)
    assert post(device, sessions={'sessions': [listened(SESSION_A)]}).get_json()['statisticsRejected'] == {'sessions': [0]}
    client.put('/api/v1/settings/client', json={'limits': {'sessionArchiveBytesPerProfile': 2 * ARCHIVE_LIMIT}},
               headers=client.csrf)
    assert 'statisticsRejected' not in post(device, sessions={'sessions': [listened(SESSION_A)]}).get_json()
    assert stored(db) == 1


def test_a_clear_or_an_erase_brings_the_size_to_zero_and_sessions_are_accepted(db, device):
    db.set_setting('client_session_archive_bytes_per_profile', str(ARCHIVE_LIMIT))
    pid = db.first_profile_id()
    pad_archive(db, ARCHIVE_LIMIT)
    assert session_archive.archive_bytes(db.data_dir, pid) == ARCHIVE_LIMIT
    db.listening_clear(NOW, profile_id=pid)
    assert session_archive.archive_bytes(db.data_dir, pid) == 0
    assert 'statisticsRejected' not in post(device, sessions={'sessions': [listened(SESSION_A)]}).get_json()
    pad_archive(db, ARCHIVE_LIMIT)
    db.erase_profile_data(pid)
    assert session_archive.archive_bytes(db.data_dir, pid) == 0
    assert 'statisticsRejected' not in post(device, sessions={'sessions': [listened(SESSION_B)]}).get_json()


def test_archive_bytes_counts_finished_files_only(db):
    pid = db.first_profile_id()
    assert session_archive.archive_bytes(db.data_dir, pid) == 0
    pad_archive(db, 1000)
    pad_archive(db, 500, 'sessions-2-1-bbbbbbbb.json')
    pad_archive(db, 7000, 'sessions-3-1-cccccccc.json.0123.tmp')
    assert session_archive.archive_bytes(db.data_dir, pid) == 1500


def test_the_admin_profile_reports_archive_bytes_and_session_count(db, device):
    client = admin(db)
    pid = db.first_profile_id()
    post(device, sessions={'sessions': [listened(SESSION_A)]})
    pad_archive(db, 4321)
    for body in (client.get('/api/v1/profiles').get_json()['profiles'][0],
                 client.post(f'/api/v1/profiles/{pid}/requests/reset', headers=client.csrf).get_json()):
        assert body['sessionCount'] == 1 and body['sessionArchiveBytes'] == 4321
    assert_response_conforms('get', '/profiles', client.get('/api/v1/profiles'))
