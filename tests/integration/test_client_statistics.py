"""Client statistics routes: stats, summary, history, insights and the wrap, over the device token."""
import time

import pytest
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from tests.integration.openapi_conformance import assert_response_conforms

bootstrap('client_statistics_', secret_key='client-statistics-secret', passphrase='client-statistics-passphrase')

import database  # noqa: E402
from api import limiter  # noqa: E402
from main_app import app  # noqa: E402

NOW = int(time.time() * 1000)
SLUG = 'statistics-example'
EPISODE = 'a1b2c3d4e5f6'
BASE = '/api/v1/client'
SYNC = f'{BASE}/listening/sync'
PW = 'correct-password-123456'
PATHS = ('/listening/stats?from=2026-01-01&to=2026-12-31&groupBy=day', '/listening/stats/summary', '/listening/history',
         '/listening/wrap/2026', '/listening/insights')
TABLES = ('listening_session_parts', 'listening_sessions', 'listening_rolled_ids', 'listening_rollups',
          'listening_statistics', 'listening_wraps', 'listening_progress', 'client_events')


def clean(conn):
    for table in TABLES:
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute('DELETE FROM listening_totals')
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
        d.create_podcast(SLUG, 'https://example.com/statistics.xml', 'Statistics Example')
        d.upsert_episode(SLUG, EPISODE, title='First episode')
    limiter.enabled = False
    clean(conn)
    yield d
    clean(conn)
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

    def headers(device_id='phone', profile_id=None):
        profile_id = profile_id or db.first_profile_id()
        if (device_id, profile_id) not in issued:
            token = issue_device(db, profile_id, device_id, app_id='app.example.player')['token']
            issued[(device_id, profile_id)] = {'Authorization': f'Bearer {token}'}
        return issued[(device_id, profile_id)]

    return headers


def listened(number, started_at, wall=600, **extra):
    return {'sessionId': f'00000000-0000-4000-8000-{number:012d}', 'slug': SLUG, 'episodeId': EPISODE,
            'startedAt': started_at, 'utcOffsetMinutes': 0, 'wallSeconds': wall, 'fromPositionSeconds': 0,
            'toPositionSeconds': wall * 2, 'endReason': 'finished', **extra}


def upload(device, *sessions, device_id='phone', profile_id=None):
    body = {'deviceId': device_id, 'clientTime': NOW, 'sessions': {'cursor': 0, 'sessions': list(sessions)}}
    reply = app.test_client().post(SYNC, json=body, headers=device(device_id, profile_id))
    assert reply.status_code == 200, reply.get_json()


def get(device, path, device_id='phone', profile_id=None):
    return app.test_client().get(BASE + path, headers=device(device_id, profile_id))


DEC_28 = 1_798_459_200_000  # 2026-12-28T12:00:00Z


@pytest.mark.parametrize('path', PATHS)
def test_no_token_is_401(db, path):
    assert app.test_client().get(BASE + path).status_code == 401


def test_the_routes_answer_and_conform(db, device):
    upload(device, listened(1, DEC_28), listened(2, DEC_28 + 86_400_000, wall=300))
    for path in PATHS:
        reply = get(device, path)
        assert reply.status_code == 200, (path, reply.get_json())
        assert_response_conforms('get', '/client' + path.split('?')[0].replace('/2026', '/{year}'), reply)
    stats = get(device, PATHS[0]).get_json()['groups']
    assert [(g['key'], g['listenedSeconds']) for g in stats] == [('2026-12-28', 600), ('2026-12-29', 300)]
    summary = get(device, PATHS[1]).get_json()
    assert summary['listenedSeconds'] == 900 and summary['sessions'] == 2 and summary['since'] == '2026-12-28'
    history = get(device, PATHS[2]).get_json()
    assert [s['sessionId'][-1] for s in history['sessions']] == ['2', '1'] and history['nextCursor'] is None
    assert get(device, PATHS[3]).get_json()['listenedSeconds'] == 900


def test_bad_arguments_are_400(db, device):
    bad = ('/listening/stats', '/listening/stats?from=2026-01-01&to=2026-12-31',
           '/listening/stats?from=2026-01-01&to=2026-12-31&groupBy=week',
           '/listening/stats?from=2026-12-31&to=2026-01-01&groupBy=day',
           '/listening/stats?from=2026-13-01&to=2026-12-31&groupBy=day',
           '/listening/stats?from=20260101&to=2026-12-31&groupBy=day',
           '/listening/stats/summary?utcOffsetMinutes=841', '/listening/stats/summary?utcOffsetMinutes=x',
           '/listening/wrap/2026?utcOffsetMinutes=-841', '/listening/history?cursor=nope')
    for path in bad:
        reply = get(device, path)
        assert reply.status_code == 400, path
        assert_response_conforms('get', '/client' + path.split('?')[0].replace('/2026', '/{year}'), reply, status=400)


def test_history_pages_with_a_cursor(db, device):
    upload(device, *[listened(n, DEC_28 + n) for n in range(1, 6)])
    first = get(device, '/listening/history?limit=2').get_json()
    second = get(device, f"/listening/history?limit=2&cursor={first['nextCursor']}").get_json()
    third = get(device, f"/listening/history?limit=2&cursor={second['nextCursor']}").get_json()
    assert [s['sessionId'][-1] for p in (first, second, third) for s in p['sessions']] == ['5', '4', '3', '2', '1']
    assert third['nextCursor'] is None


def test_the_wrap_is_404_for_a_year_without_listening_and_a_future_year(db, device):
    upload(device, listened(1, DEC_28))
    for year in (2025, 2099, 1999, 2101, 'x', '-1', '20.5'):
        reply = get(device, f'/listening/wrap/{year}')
        assert reply.status_code == 404, year
        assert_response_conforms('get', '/client/listening/wrap/{year}', reply, status=404)


def test_another_profile_sees_none_of_it_and_a_second_device_sees_all_of_it(db, device):
    other = db.create_profile('second.user', 'Second')['id']
    upload(device, listened(1, DEC_28))
    upload(device, listened(2, DEC_28, wall=60), device_id='tablet', profile_id=other)
    assert get(device, PATHS[1], 'watch').get_json()['sessions'] == 1
    assert get(device, PATHS[1], 'tablet', other).get_json()['listenedSeconds'] == 60
    assert [s['sessionId'][-1] for s in get(device, PATHS[2], 'tablet', other).get_json()['sessions']] == ['2']


def test_capabilities_report_sessions(db, device):
    assert get(device, '/capabilities').get_json()['features']['sessions'] is True


def test_insights_from_progress(db, device):
    body = {'deviceId': 'phone', 'clientTime': NOW, 'progress': [
        {'slug': SLUG, 'episodeId': EPISODE, 'positionSeconds': 500.0, 'durationSeconds': 1000.0, 'played': False,
         'changedAt': NOW}]}
    assert app.test_client().post(SYNC, json=body, headers=device()).status_code == 200
    shows = get(device, PATHS[4]).get_json()['shows']
    assert [(s['episodesStarted'], s['episodesFinished'], s['medianDropOffFraction']) for s in shows] == [(1, 0, 0.5)]
