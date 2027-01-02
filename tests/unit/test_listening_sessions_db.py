"""Sessions in the sync: storage, idempotency, the counter switch, titles and the cursor page."""
import json

import pytest

import listening_sync
from database import Database
from listening_sync import validate_request

NOW = 1_800_000_000_000
SESSION_A = '0b7c1a52-3f0e-4d6e-9c1a-5a8e2f4d7b10'
SESSION_B = '5d2e9f3c-8a41-4b7d-b2a6-1c3e7f9a0d22'
SHOW_KEY = '9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d'
DAY_MS = 86_400_000


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.create_podcast('example-podcast', 'https://example.com/a.xml', 'Example Podcast')
    instance.upsert_episode('example-podcast', 'a1b2c3d4e5f0', title='Episode 0')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def session(session_id=SESSION_A, **extra):
    return {'sessionId': session_id, 'slug': 'example-podcast', 'episodeId': 'a1b2c3d4e5f0',
            'startedAt': NOW, 'utcOffsetMinutes': 0, 'wallSeconds': 600, 'fromPositionSeconds': 0,
            'toPositionSeconds': 900, 'endReason': 'paused', **extra}


def day(date='2027-01-08', slug='example-podcast', **counters):
    return {'deviceId': 'device-a', 'day': date, 'slug': slug, 'listened': 100, **counters}


def sync(db, device='device-a', sessions=None, statistics=None, progress=(), since=0, pull=True):
    body = {'deviceId': device, 'clientTime': NOW, 'since': since, 'progress': list(progress), 'pull': pull}
    if sessions is not None:
        body['sessions'] = sessions
    if statistics is not None:
        body['statistics'] = statistics
    return listening_sync.sync(db, validate_request(body), NOW, profile_id=1)


def block(*sessions, cursor=0):
    return {'cursor': cursor, 'sessions': list(sessions)}


def rows(db, table):
    return db.get_connection().execute(f'SELECT * FROM {table}').fetchall()  # noqa: S608


def test_session_uploaded_twice_is_stored_once(db):
    sync(db, sessions=block(session()))
    sync(db, sessions=block(session()))
    assert len(rows(db, 'listening_sessions')) == 1
    assert len(rows(db, 'listening_session_parts')) == 1
    sync(db, 'device-b', sessions=block(session(wallSeconds=5000)))
    stored = rows(db, 'listening_sessions')
    assert len(stored) == 1 and stored[0]['wall_seconds'] == 600 and stored[0]['device_id'] == 'device-a'


def test_the_same_id_twice_in_one_request_is_stored_once(db):
    sync(db, sessions=block(session(), session(wallSeconds=30)))
    assert [r['wall_seconds'] for r in rows(db, 'listening_sessions')] == [600]


def test_a_rolled_up_id_is_ignored(db):
    db.get_connection().execute("INSERT INTO listening_rolled_ids (profile_id, session_id) VALUES (1, ?)", (SESSION_A,))
    db.get_connection().commit()
    sync(db, sessions=block(session()))
    assert rows(db, 'listening_sessions') == []


def test_a_day_with_sessions_is_not_also_counted_from_the_daily_counters(db):
    sync(db, statistics={'cursor': 0, 'days': [day(listened=100)]})
    sync(db, sessions=block(session()))
    assert len(rows(db, 'listening_statistics')) == 1 and len(rows(db, 'listening_session_parts')) == 1
    reply = sync(db, statistics={'cursor': 0, 'days': [day(date='2027-01-09', listened=50), day(listened=900)]})
    assert len(rows(db, 'listening_statistics')) == 1
    assert rows(db, 'listening_statistics')[0]['listened'] == 100
    assert [d['day'] for d in reply['statistics']['days']] == ['2027-01-08']


def test_counters_sent_after_the_first_session_are_accepted_over_the_statistics_limit(db):
    sync(db, sessions=block(session()))
    db.set_setting('client_statistics_rows_per_profile', '10000')
    db.get_connection().execute("UPDATE listening_totals SET stats_rows = 10000 WHERE profile_id = 1")
    db.get_connection().commit()
    reply = sync(db, statistics={'cursor': 0, 'days': [day()]})
    assert reply['statistics']['days'] == []
    db.get_connection().execute("UPDATE listening_totals SET stats_rows = 0 WHERE profile_id = 1")
    db.get_connection().execute("DELETE FROM settings WHERE key = 'client_statistics_rows_per_profile'")
    db.get_connection().commit()


def test_counters_in_the_request_with_the_first_session_still_count(db):
    sync(db, sessions=block(session()), statistics={'cursor': 0, 'days': [day()]})
    assert len(rows(db, 'listening_statistics')) == 1
    assert db.get_connection().execute(
        "SELECT counters_closed FROM listening_totals WHERE profile_id = 1").fetchone()[0] == 1


def test_a_session_block_without_sessions_does_not_close_the_counters(db):
    sync(db, sessions=block())
    sync(db, statistics={'cursor': 0, 'days': [day()]})
    assert len(rows(db, 'listening_statistics')) == 1


def test_statistics_writes_touch_the_version(db):
    def version():
        row = db.get_connection().execute("SELECT stats_version FROM listening_totals WHERE profile_id = 1").fetchone()
        return row[0] if row else 0
    sync(db, statistics={'cursor': 0, 'days': [day()]})
    first = version()
    assert first > 0
    sync(db, statistics={'cursor': 0, 'days': [day()]})
    assert version() == first
    sync(db, sessions=block(session()))
    assert version() > first


def test_ad_time_is_stored_at_arrival(db):
    sent = session(originalFromPositionSeconds=100, originalToPositionSeconds=160, fromPositionSeconds=100,
                   toPositionSeconds=150, wallSeconds=50)
    sync(db, sessions=block(sent))
    db.get_connection().execute("UPDATE episode_details SET applied_cuts_json = '[[100, 150]]'")
    db.get_connection().execute("UPDATE episodes SET processed_version = 9")
    db.get_connection().commit()
    page = sync(db, 'device-b', sessions=block())['sessions']
    assert page['sessions'][0]['adSecondsSaved'] == 10.0


def test_session_for_unknown_feed_is_stored_with_slug_as_key(db):
    sync(db, sessions=block(session(slug='gone-podcast', episodeId='x')))
    stored = rows(db, 'listening_sessions')[0]
    assert stored['show_key'] == 'gone-podcast' and stored['show_title'] is None and stored['episode_title'] is None


def test_show_key_from_the_feed_and_from_the_body(db):
    sync(db, sessions=block(session()))
    assert rows(db, 'listening_sessions')[0]['show_key'] != 'example-podcast'
    sync(db, sessions=block(session(SESSION_B, showKey=SHOW_KEY.upper())))
    by_id = {r['session_id']: r['show_key'] for r in rows(db, 'listening_sessions')}
    assert by_id[SESSION_B] == SHOW_KEY


def test_titles_are_kept_after_the_feed_is_deleted(db):
    sync(db, sessions=block(session()))
    db.delete_podcast('example-podcast')
    page = sync(db, 'device-b', sessions=block())['sessions']['sessions'][0]
    assert page['title'] == 'Episode 0' and page['showTitle'] == 'Example Podcast'


def test_the_response_has_sessions_only_when_sent_and_pulled(db):
    sync(db, sessions=block(session()))
    assert 'sessions' not in sync(db, 'device-b')
    assert 'sessions' not in sync(db, 'device-b', sessions=block(), pull=False)
    assert sync(db, 'device-b', sessions=block())['sessions']['sessions'][0]['sessionId'] == SESSION_A


def test_sessions_page_pagination_excludes_own_newer_writes(db, monkeypatch):
    monkeypatch.setattr(listening_sync, 'PAGE_SIZE', 2)
    first = sync(db, sessions=block(*[session(f'00000000-0000-4000-8000-00000000000{n}') for n in range(5)]))
    assert first['sessions']['sessions'] == []
    seen = []
    cursor = 0
    for _ in range(5):
        page = sync(db, 'device-b', sessions=block(cursor=cursor))['sessions']
        seen += [s['sessionId'] for s in page['sessions']]
        cursor = page['cursor']
        if not page['hasMore']:
            break
    assert len(seen) == 5 and len(set(seen)) == 5
    mine = sync(db, sessions=block(cursor=0))['sessions']
    assert len(mine['sessions']) == 2 and mine['hasMore'] is True


def test_cursor_above_top_resets(db):
    sync(db, sessions=block(session()))
    page = sync(db, 'device-b', sessions=block(cursor=10_000))['sessions']
    assert [s['sessionId'] for s in page['sessions']] == [SESSION_A]


def test_stored_session_carries_the_device_and_every_field(db):
    sync(db, sessions=block(session(speed=1.5, trimSavedSeconds=12, skippedSeconds=3, endReason='finished')))
    got = sync(db, 'device-b', sessions=block())['sessions']['sessions'][0]
    assert got['deviceId'] == 'device-a' and got['speed'] == 1.5 and got['skippedSeconds'] == 3
    assert got['trimSavedSeconds'] == 12 and got['endReason'] == 'finished' and got['audio'] == 'clean'
    assert got['utcOffsetMinutes'] == 0 and got['startedAt'] == NOW and got['mediaVersion'] is None
    json.dumps(got)


def test_session_count_needs_no_scan(db):
    conn = db.get_connection()
    sync(db, sessions=block(session(), session(SESSION_B)))
    assert db.listening_session_count(conn, profile_id=1) == 2
    conn.execute("DELETE FROM listening_sessions WHERE session_id = ?", (SESSION_B,))
    conn.commit()
    assert db.listening_session_count(conn, profile_id=1) == 1
    assert conn.execute("SELECT session_rows FROM listening_totals WHERE profile_id = 1").fetchone()[0] == 1


def test_a_session_in_a_failing_request_is_not_kept(db, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError('boom')
    monkeypatch.setattr(db, 'listening_changes', boom)
    with pytest.raises(RuntimeError):
        sync(db, sessions=block(session()))
    assert rows(db, 'listening_sessions') == []


def over_the_limit(db, limit=10_000):
    db.set_setting('client_sessions_per_profile', str(limit))
    conn = db.get_connection()
    conn.execute("INSERT INTO listening_totals (profile_id, session_rows) VALUES (1, ?) "
                 "ON CONFLICT(profile_id) DO UPDATE SET session_rows = excluded.session_rows",
                 (limit + listening_sync.MAX_ITEMS + 1,))
    conn.commit()


def reset_limit(db):
    conn = db.get_connection()
    conn.execute("UPDATE listening_totals SET session_rows = 0 WHERE profile_id = 1")
    conn.execute("DELETE FROM settings WHERE key = 'client_sessions_per_profile'")
    conn.commit()


def test_a_full_store_refuses_new_sessions_lists_them_and_keeps_progress(db):
    over_the_limit(db)
    try:
        reply = sync(db, sessions=block(session(SESSION_A), session(SESSION_B)),
                     progress=[{'slug': 'example-podcast', 'episodeId': 'a1b2c3d4e5f0', 'positionSeconds': 33.0,
                                'played': False, 'changedAt': NOW}])
        assert reply['statisticsRejected'] == {'sessions': [0, 1]}
        assert rows(db, 'listening_sessions') == []
        assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)['positionSeconds'] == 33.0
    finally:
        reset_limit(db)


def test_a_session_that_is_already_stored_is_not_listed_as_refused(db):
    sync(db, sessions=block(session(SESSION_A)))
    over_the_limit(db)
    try:
        reply = sync(db, sessions=block(session(SESSION_B), session(SESSION_A)))
        assert reply['statisticsRejected'] == {'sessions': [0]}
    finally:
        reset_limit(db)


def test_the_same_new_id_twice_while_over_the_limit_refuses_both_and_a_stored_id_is_ignored(db):
    sync(db, sessions=block(session(SESSION_A)))
    over_the_limit(db)
    try:
        reply = sync(db, sessions=block(session(SESSION_B), session(SESSION_B, wallSeconds=30), session(SESSION_A)))
        assert reply['statisticsRejected'] == {'sessions': [0, 1]}
        assert [r['session_id'] for r in rows(db, 'listening_sessions')] == [SESSION_A]
    finally:
        reset_limit(db)


def test_a_refused_session_block_leaves_the_counters_open(db):
    over_the_limit(db)
    try:
        reply = sync(db, sessions=block(session()), statistics={'cursor': 0, 'days': [day()]})
        assert reply['statisticsRejected'] == {'sessions': [0]}
        assert len(rows(db, 'listening_statistics')) == 1
        assert db.listening_counters_closed(db.get_connection(), profile_id=1) is False
    finally:
        reset_limit(db)


def test_a_request_with_nothing_refused_has_no_statistics_rejected(db):
    assert 'statisticsRejected' not in sync(db, sessions=block(session()), statistics={'cursor': 0, 'days': [day()]})
    assert 'statisticsRejected' not in sync(db, sessions=block(session(SESSION_B)), pull=False)
