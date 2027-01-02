"""Clearing, deleting and erasing listening data: sessions, rollups, wraps, rolled ids and archive files."""
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import listening_rollup
import session_archive
import listening_sync
from database import Database
from listening_sync import validate_request
from utils.source_guid import show_key

NOW = 1_800_000_000_000
DAY_MS = 86_400_000
NEW_TABLES = ('listening_session_parts', 'listening_sessions', 'listening_rollups', 'listening_rolled_ids',
              'listening_wraps')
SLUGS = ('example-podcast', 'other-podcast')


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    for slug in SLUGS:
        instance.create_podcast(slug, f'https://example.com/{slug}.xml', slug.title())
        instance.upsert_episode(slug, 'a1b2c3d4e5f0', title='Episode 0')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def key_of(db, slug):
    return show_key(db.get_podcast_row(slug))


def make(db, number, slug='example-podcast', **extra):
    return {'sessionId': f'00000000-0000-4000-8000-{number:012d}', 'slug': slug, 'episodeId': 'a1b2c3d4e5f0',
            'showKey': key_of(db, slug), 'showTitle': slug.title(), 'episodeTitle': 'Episode 0',
            'mediaVersion': None, 'audio': 'clean', 'startedAt': NOW + number * DAY_MS, 'utcOffsetMinutes': 0,
            'wallSeconds': 100 + number, 'fromPositionSeconds': 0, 'toPositionSeconds': 200 + number,
            'originalFromPositionSeconds': 0, 'originalToPositionSeconds': 230 + number, 'speed': 1.0,
            'trimSavedSeconds': 0, 'skippedSeconds': 1, 'endReason': 'finished' if number % 4 == 0 else 'paused',
            **extra}


def store(db, sessions, profile_id=1):
    with db.transaction(immediate=True) as conn:
        db.listening_add_sessions(conn, sessions, profile_id=profile_id, device_id='device-a')


def roll(db, count, profile_id=1):
    """Archive and roll up the oldest sessions of the profile, as the cap does."""
    conn = db.get_connection()
    rows = db.listening_oldest_sessions(conn, count, profile_id=profile_id)
    listening_rollup.archive_sessions(db.data_dir, db.get_profile(profile_id), rows)
    with db.transaction(immediate=True) as tx:
        db.listening_roll_up(tx, [r['session_id'] for r in rows], profile_id=profile_id)


def count(db, table, profile_id=1):
    return db.get_connection().execute(
        f'SELECT COUNT(*) FROM {table} WHERE profile_id = ?', (profile_id,)).fetchone()[0]  # noqa: S608


def totals(db, profile_id=1):
    return dict(db.get_connection().execute(
        "SELECT session_rows, counters_closed, stats_version FROM listening_totals WHERE profile_id = ?",
        (profile_id,)).fetchone() or {})


def files(db, profile_id=1):
    folder = session_archive.archive_dir(db.data_dir, profile_id)
    return sorted(folder.glob('*')) if folder.exists() else []


def seed(db, profile_id, base):
    """Six sessions over two shows, the oldest four rolled into an archive file, a wrap and a counter."""
    sessions = [make(db, base + n, SLUGS[n % 2]) for n in range(6)]
    store(db, sessions, profile_id)
    roll(db, 4, profile_id)
    db.get_connection().execute(
        "INSERT INTO listening_wraps (profile_id, year, version, body, announced) VALUES (?, 2027, 1, '{}', 1)",
        (profile_id,))
    db.get_connection().commit()
    with db.transaction(immediate=True) as conn:
        db.listening_apply_statistics(conn, [
            {'deviceId': 'device-a', 'day': '2026-12-25', 'slug': SLUGS[0], 'listened': 600, 'savedBySpeed': 0,
             'savedByTrimming': 0, 'skipped': 0, 'savedByAdCuts': 0}], profile_id=profile_id)


@pytest.fixture
def two(db):
    second = db.create_profile('second.user', 'Second')['id']
    seed(db, 1, 1)
    seed(db, second, 100)
    return second


def assert_untouched(db, profile_id, before_rows, before_files):
    assert {t: count(db, t, profile_id) for t in NEW_TABLES} == before_rows
    assert files(db, profile_id) == before_files


def snapshot(db, profile_id):
    return {t: count(db, t, profile_id) for t in NEW_TABLES}, files(db, profile_id)


def assert_removed(db, profile_id):
    assert {t: count(db, t, profile_id) for t in NEW_TABLES} == dict.fromkeys(NEW_TABLES, 0)
    assert files(db, profile_id) == []


def test_clearing_a_profile_removes_its_sessions_rollups_wraps_and_archive_files_and_no_other_profiles(db, two):
    assert all(v > 0 for v in snapshot(db, 1)[0].values()) and len(files(db)) == 1
    other = snapshot(db, two)
    before = totals(db)
    library = db.listening_library_id(db.get_connection(), 1)
    db.listening_clear(NOW, profile_id=1)
    assert_removed(db, 1)
    assert snapshot(db, two) == other
    after = totals(db)
    assert after['session_rows'] == 0 and after['counters_closed'] == 0
    assert after['stats_version'] > before['stats_version']
    assert db.listening_library_id(db.get_connection(), 1) != library


def test_counters_count_again_after_a_full_clear(db, two):
    assert db.listening_counters_closed(db.get_connection(), profile_id=1)
    db.listening_clear(NOW, profile_id=1)
    assert not db.listening_counters_closed(db.get_connection(), profile_id=1)
    body = {'deviceId': 'device-a', 'clientTime': NOW, 'since': 0, 'pull': True,
            'statistics': {'cursor': 0, 'days': [{'deviceId': 'device-a', 'day': '2027-01-02', 'slug': SLUGS[0],
                                                  'listened': 50}]}}
    listening_sync.sync(db, validate_request(body), NOW, profile_id=1)
    assert count(db, 'listening_statistics') == 1
    body = {'deviceId': 'device-a', 'clientTime': NOW, 'since': 0, 'pull': True,
            'sessions': {'cursor': 0, 'sessions': [make(db, 1)]}}
    listening_sync.sync(db, validate_request(body), NOW, profile_id=1)
    assert count(db, 'listening_sessions') == 1 and db.listening_counters_closed(db.get_connection(), profile_id=1)


def test_a_sync_after_a_clear_returns_no_sessions_for_any_cursor(db, two):
    body = {'deviceId': 'device-b', 'clientTime': NOW, 'since': 0, 'pull': True, 'sessions': {'cursor': 0}}
    before = listening_sync.sync(db, validate_request(body), NOW, profile_id=1)
    assert before['sessions']['sessions'] and before['sessions']['cursor'] > 0
    stale = before['sessions']['cursor']
    db.listening_clear(NOW, profile_id=1)
    for cursor in (0, stale, stale - 1):
        body['sessions'] = {'cursor': cursor}
        answer = listening_sync.sync(db, validate_request(body), NOW, profile_id=1)
        assert answer['sessions']['sessions'] == [] and answer['sessions']['cursor'] == 0


def test_an_erase_makes_a_device_with_an_old_cursor_resync_and_read_sessions_from_zero(db, two):
    body = {'deviceId': 'device-b', 'clientTime': NOW, 'since': 0, 'pull': True,
            'sessions': {'cursor': 0}, 'statistics': {'cursor': 0}, 'items': {'cursor': 0}}
    first = listening_sync.sync(db, validate_request(body), NOW, profile_id=1)
    body['since'] = first['cursor']
    db.erase_profile_data(1)
    with db.transaction(immediate=True) as conn:
        db.listening_add_sessions(conn, [make(db, 500)], profile_id=1, device_id='device-a')
    body['sessions'] = {'cursor': first['sessions']['cursor']}
    answer = listening_sync.sync(db, validate_request(body), NOW, profile_id=1)
    assert answer['resync'] is True
    assert [s['sessionId'] for s in answer['sessions']['sessions']] == [make(db, 500)['sessionId']]


def test_clear_limited_to_one_feed_removes_only_that_feeds_sessions_and_rollup_rows(db, two):
    keep_key, gone_key = key_of(db, SLUGS[1]), key_of(db, SLUGS[0])
    other = snapshot(db, two)
    before = totals(db)
    before_ids = count(db, 'listening_rolled_ids')
    db.listening_clear(NOW, SLUGS[0], profile_id=1)
    conn = db.get_connection()
    assert {r[0] for r in conn.execute("SELECT DISTINCT show_key FROM listening_sessions WHERE profile_id = 1")} == {keep_key}
    assert {r[0] for r in conn.execute("SELECT DISTINCT show_key FROM listening_session_parts WHERE profile_id = 1")} == {keep_key}
    assert {r[0] for r in conn.execute("SELECT DISTINCT show_key FROM listening_rollups WHERE profile_id = 1")} == {keep_key}
    assert gone_key != keep_key
    assert count(db, 'listening_wraps') == 1
    assert count(db, 'listening_rolled_ids') >= before_ids
    assert totals(db)['stats_version'] > before['stats_version']
    assert totals(db)['session_rows'] == count(db, 'listening_sessions')
    assert snapshot(db, two) == other


def test_a_removed_session_that_a_device_uploads_again_is_ignored(db, two):
    removed = [make(db, n + 1, SLUGS[n % 2]) for n in range(6) if n % 2 == 0]
    db.listening_clear(NOW, SLUGS[0], profile_id=1)
    body = {'deviceId': 'device-b', 'clientTime': NOW, 'since': 0, 'pull': True,
            'sessions': {'cursor': 0, 'sessions': removed}}
    answer = listening_sync.sync(db, validate_request(body), NOW, profile_id=1)
    assert answer['sessions']['sessions'] == [] or all(
        s['slug'] != SLUGS[0] for s in answer['sessions']['sessions'])
    keys = {r[0] for r in db.get_connection().execute("SELECT show_key FROM listening_sessions WHERE profile_id = 1")}
    assert key_of(db, SLUGS[0]) not in keys


def test_a_feed_limited_clear_removes_the_show_from_an_archive_file_holding_two_shows(db):
    store(db, [make(db, n, SLUGS[n % 2]) for n in range(1, 5)])
    roll(db, 4)
    [path] = files(db)
    shows = {s['showSourceId'] for s in json.loads(path.read_text())['sessions']}
    assert shows == {key_of(db, SLUGS[0]), key_of(db, SLUGS[1])}
    db.listening_clear(NOW, SLUGS[0], profile_id=1)
    document = json.loads(path.read_text())
    assert {s['showSourceId'] for s in document['sessions']} == {key_of(db, SLUGS[1])}
    assert [s['sourceId'] for s in document['shows']] == [key_of(db, SLUGS[1])]
    assert len(document['sessions']) == 2
    assert count(db, 'listening_rollups') == 1


def test_profile_deletion_removes_sessions_rollups_archives(db, two):
    other = snapshot(db, 1)
    assert db.delete_profile(two)
    assert_removed(db, two)
    assert snapshot(db, 1) == other
    assert not session_archive.archive_dir(db.data_dir, two).exists()


def test_erase_my_data_removes_the_same_and_keeps_profile_and_devices(db, two):
    other = snapshot(db, two)
    assert db.erase_profile_data(1)
    assert_removed(db, 1)
    assert snapshot(db, two) == other
    assert db.get_profile(1) is not None
    assert not db.listening_counters_closed(db.get_connection(), profile_id=1)


def test_a_file_that_cannot_be_removed_is_logged_and_does_not_undo_the_erase(db, two, monkeypatch, caplog):
    def refuse(path, ignore_errors=False, onerror=None, *, onexc=None, **_):
        onexc(Path.unlink, str(path), PermissionError('secret detail'))

    monkeypatch.setattr(session_archive.shutil, 'rmtree', refuse)
    with caplog.at_level(logging.WARNING):
        assert db.erase_profile_data(1)
    assert count(db, 'listening_sessions') == 0 and count(db, 'listening_rollups') == 0
    assert len(files(db)) == 1
    text = caplog.text
    assert 'PermissionError' in text and 'profile 1' in text and 'secret detail' not in text
    assert session_archive.remove_archive(db.data_dir, 1) is True


def test_remove_archive_reports_nothing_left_when_it_is_clean(db, two):
    assert session_archive.remove_archive(db.data_dir, 1) is False
    assert session_archive.remove_archive(db.data_dir, 1) is False


def test_deleting_a_feed_or_an_episode_leaves_sessions_parts_rollups_and_totals(db, two):
    def state():
        conn = db.get_connection()
        sums = conn.execute("SELECT SUM(listened_ms), SUM(sessions) FROM listening_session_parts").fetchone()
        roll_sums = conn.execute("SELECT SUM(listened_ms), SUM(sessions) FROM listening_rollups").fetchone()
        return (snapshot(db, 1), tuple(sums), tuple(roll_sums), count(db, 'listening_statistics'),
                totals(db)['session_rows'])

    before = state()
    db.delete_episode_rows(SLUGS[0], ['a1b2c3d4e5f0'], storage=MagicMock())
    assert state() == before
    assert db.delete_podcast(SLUGS[0])
    assert state() == before


def raise_limit_low(db):
    db.set_setting('client_sessions_per_profile', '5')


@pytest.fixture
def no_wait(monkeypatch):
    """A removal that meets the roll's lock gives up at once, as another worker's erase would after its wait."""
    monkeypatch.setattr(session_archive, 'REMOVE_LOCK_WAIT', 0)
    monkeypatch.setattr(listening_rollup, 'ROLLUP_LOCK_WAIT', 0)


def test_a_clear_that_lands_before_the_archive_write_leaves_no_file_and_no_change(db, monkeypatch, no_wait):
    store(db, [make(db, n) for n in range(1, 9)])
    raise_limit_low(db)
    real = listening_rollup.archive_sessions

    def clear_first(data_dir, profile, rows):
        db.erase_profile_data(1)
        return real(data_dir, profile, rows)

    monkeypatch.setattr(listening_rollup, 'archive_sessions', clear_first)
    assert listening_rollup.roll_up_if_needed(db, 1) == 0
    assert files(db) == [] and not session_archive.archive_dir(db.data_dir, 1).exists()
    assert count(db, 'listening_rollups') == 0 and count(db, 'listening_rolled_ids') == 0


def test_a_clear_that_lands_between_the_archive_write_and_the_transaction_leaves_no_file(db, monkeypatch):
    store(db, [make(db, n) for n in range(1, 9)])
    raise_limit_low(db)
    real = listening_rollup.archive_sessions

    def clear_after(data_dir, profile, rows):
        path = real(data_dir, profile, rows)
        # the erase has committed and waits for the lock to remove the folder
        db.get_connection().execute("DELETE FROM listening_sessions WHERE profile_id = 1")
        db.get_connection().commit()
        assert path.exists()
        return path

    monkeypatch.setattr(listening_rollup, 'archive_sessions', clear_after)
    assert listening_rollup.roll_up_if_needed(db, 1) == 0
    assert files(db) == [] and not session_archive.archive_dir(db.data_dir, 1).exists()
    assert count(db, 'listening_rollups') == 0 and count(db, 'listening_rolled_ids') == 0


def test_a_real_erase_between_the_archive_write_and_the_transaction_leaves_no_file(db, monkeypatch, no_wait):
    store(db, [make(db, n) for n in range(1, 9)])
    raise_limit_low(db)
    real = listening_rollup.archive_sessions

    def erase_after(data_dir, profile, rows):
        path = real(data_dir, profile, rows)
        assert db.erase_profile_data(1)
        return path

    monkeypatch.setattr(listening_rollup, 'archive_sessions', erase_after)
    assert listening_rollup.roll_up_if_needed(db, 1) == 0
    assert files(db) == [] and count(db, 'listening_rollups') == 0


def test_a_rollup_that_starts_after_an_erase_writes_nothing(db):
    store(db, [make(db, n) for n in range(1, 9)])
    raise_limit_low(db)
    db.erase_profile_data(1)
    assert listening_rollup.roll_up_if_needed(db, 1) == 0
    assert not session_archive.archive_dir(db.data_dir, 1).exists()
    assert count(db, 'listening_rollups') == 0 and count(db, 'listening_rolled_ids') == 0


def test_an_erase_after_a_completed_rollup_removes_the_file(db):
    store(db, [make(db, n) for n in range(1, 9)])
    raise_limit_low(db)
    assert listening_rollup.roll_up_if_needed(db, 1) == 8
    assert len(files(db)) == 1
    db.erase_profile_data(1)
    assert not session_archive.archive_dir(db.data_dir, 1).exists() and count(db, 'listening_rollups') == 0


def test_the_same_batch_rolled_twice_leaves_one_file_with_every_session_and_the_totals(db):
    store(db, [make(db, n) for n in range(1, 9)])
    conn = db.get_connection()
    rows = db.listening_oldest_sessions(conn, 8, profile_id=1)
    profile = db.get_profile(1)
    assert listening_rollup._roll_batch(db, profile, rows) == 8
    [path] = files(db)
    total = conn.execute("SELECT SUM(listened_ms), SUM(sessions) FROM listening_rollups").fetchone()
    assert listening_rollup._roll_batch(db, profile, rows) == -1
    assert files(db) == [path]
    assert len(json.loads(path.read_text())['sessions']) == 8
    assert conn.execute("SELECT SUM(listened_ms), SUM(sessions) FROM listening_rollups").fetchone()[:] == total[:]
    assert not list(path.parent.glob('*.tmp'))


def test_a_rollup_that_cannot_take_the_lock_skips_the_round_and_changes_nothing(db, monkeypatch):
    store(db, [make(db, n) for n in range(1, 9)])
    raise_limit_low(db)
    monkeypatch.setattr(listening_rollup, 'ROLLUP_LOCK_WAIT', 0)
    with listening_rollup.archive_lock(db.data_dir, 1, 0) as held:
        assert held
        assert listening_rollup.roll_up_if_needed(db, 1) == 0
    assert count(db, 'listening_sessions') == 8 and files(db) == []
    assert listening_rollup.roll_up_if_needed(db, 1) == 8


def test_the_lock_is_released_when_the_work_under_it_raises(db):
    with pytest.raises(RuntimeError):
        with listening_rollup.archive_lock(db.data_dir, 1, 0) as held:
            assert held
            raise RuntimeError('boom')
    with listening_rollup.archive_lock(db.data_dir, 1, 0) as held:
        assert held


def test_a_removal_that_meets_the_lock_reports_a_file_left_behind(db, two, caplog):
    with listening_rollup.archive_lock(db.data_dir, 1, 0):
        session_archive.REMOVE_LOCK_WAIT, saved = 0, session_archive.REMOVE_LOCK_WAIT
        try:
            assert session_archive.remove_archive(db.data_dir, 1) is True
        finally:
            session_archive.REMOVE_LOCK_WAIT = saved
    assert len(files(db)) == 1


def test_a_rollup_after_a_completed_roll_keeps_its_file(db):
    store(db, [make(db, n) for n in range(1, 9)])
    raise_limit_low(db)
    assert listening_rollup.roll_up_if_needed(db, 1) == 8
    assert len(files(db)) == 1 and count(db, 'listening_rolled_ids') == 8
