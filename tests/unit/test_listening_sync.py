"""Listening progress tables and the sync merge: migration, cascade, ordering, clocks, paging, rollback."""
import json
from contextlib import contextmanager

import pytest

import listening_sync
from database import Database
from listening_sync import validate_request

NOW = 1_800_000_000_000
MINUTE = 60_000


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.create_podcast('example-podcast', 'https://example.com/a.xml', 'Example Podcast')
    for number in range(3):
        instance.upsert_episode('example-podcast', f'a1b2c3d4e5f{number}', title=f'Episode {number}')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def ep(number=0):
    return {'slug': 'example-podcast', 'episodeId': f'a1b2c3d4e5f{number}'}


def item(number=0, position=10.0, at=NOW, **extra):
    return {**ep(number), 'positionSeconds': position, 'played': False, 'changedAt': at, **extra}


def sync(db, device='device-a', progress=(), since=0, client_time=NOW, up_next=None, now=NOW, statistics=None,
         items=None, pull=True):
    body = {'deviceId': device, 'clientTime': client_time, 'since': since, 'progress': list(progress), 'pull': pull}
    if up_next is not None:
        body['upNext'] = up_next
    if statistics is not None:
        body['statistics'] = statistics
    if items is not None:
        body['items'] = items
    return listening_sync.sync(db, validate_request(body), now, profile_id=1)


def tables(db):
    return {r['name'] for r in db.get_connection().execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_fresh_database_has_the_tables_and_indexes(db):
    assert {'listening_progress', 'listening_up_next', 'listening_up_next_state'} <= tables(db)
    indexes = {r['name'] for r in db.get_connection().execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert 'idx_listening_progress_seq' in indexes
    assert 'idx_listening_progress_tombstones' not in indexes


def test_migration_adds_tables_to_an_existing_database_and_keeps_data(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    old = Database(data_dir=str(tmp_path))
    old.create_podcast('example-podcast', 'https://example.com/a.xml', 'Example Podcast')
    conn = old.get_connection()
    for table in ('listening_up_next_state', 'listening_up_next', 'listening_progress'):
        conn.execute(f'DROP TABLE {table}')
    conn.commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    assert {'listening_progress', 'listening_up_next', 'listening_up_next_state'} <= tables(upgraded)
    names = {r['name'] for r in upgraded.get_connection().execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert 'idx_listening_progress_seq' in names
    assert upgraded.get_podcast_by_slug('example-podcast')
    Database._instance = None  # type: ignore[attr-defined]


def test_first_sync_returns_everything_to_a_second_device(db):
    sync(db, 'device-a', [item(0, 42.0), item(1, 7.0)])
    result = sync(db, 'device-b')
    assert {e['episodeId']: e['positionSeconds'] for e in result['progress']} == {
        'a1b2c3d4e5f0': 42.0, 'a1b2c3d4e5f1': 7.0}
    assert result['cursor'] >= 2 and result['hasMore'] is False and result['skipped'] == []


def test_a_device_does_not_receive_its_own_changes(db):
    first = sync(db, 'device-a', [item(0)])
    assert first['progress'] == []
    again = sync(db, 'device-a', since=first['cursor'])
    assert again['progress'] == [] and again['cursor'] == first['cursor']


def test_seq_strictly_increases_across_both_tables(db):
    one = sync(db, 'device-a', [item(0)])
    two = sync(db, 'device-a', [item(1)], up_next={'changedAt': NOW, 'items': [ep(0)]}, since=one['cursor'])
    three = sync(db, 'device-a', [item(2)], since=two['cursor'])
    assert one['cursor'] < two['cursor'] < three['cursor']
    conn = db.get_connection()
    seqs = [r['seq'] for r in conn.execute('SELECT seq FROM listening_progress')]
    assert len(set(seqs)) == len(seqs)
    assert db.listening_up_next_state(conn, profile_id=1)['seq'] not in seqs


def test_newest_change_wins_in_both_orders(db):
    sync(db, 'device-a', [item(0, 10.0, NOW - 5000)])
    sync(db, 'device-b', [item(0, 99.0, NOW - 1000)])
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)['positionSeconds'] == 99.0
    sync(db, 'device-c', [item(0, 5.0, NOW - 9000)])
    stored = db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)
    assert stored['positionSeconds'] == 99.0 and stored['deviceId'] == 'device-b'


def test_equal_timestamps_resolve_to_the_higher_device_id_in_either_order(db):
    sync(db, 'device-a', [item(0, 1.0, NOW)])
    sync(db, 'device-b', [item(0, 2.0, NOW)])
    sync(db, 'device-a', [item(0, 3.0, NOW)])
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)['positionSeconds'] == 2.0


def test_a_fast_clock_is_corrected(db):
    sync(db, 'fast', [item(0, 50.0, NOW + 10 * MINUTE - MINUTE)], client_time=NOW + 10 * MINUTE)
    stored = db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)
    assert stored['changedAt'] == NOW - MINUTE


def test_a_slow_clock_is_corrected_so_a_later_real_change_wins(db):
    sync(db, 'fast', [item(0, 50.0, NOW + 10 * MINUTE - 2 * MINUTE)], client_time=NOW + 10 * MINUTE)
    sync(db, 'slow', [item(0, 80.0, NOW - 10 * MINUTE - MINUTE)], client_time=NOW - 10 * MINUTE)
    stored = db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)
    assert stored['positionSeconds'] == 80.0 and stored['changedAt'] == NOW - MINUTE


def test_a_corrected_time_in_the_future_is_clamped_to_server_time(db):
    sync(db, 'device-a', [item(0, 5.0, NOW + 5 * MINUTE)])
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)['changedAt'] == NOW


def test_a_tombstone_reaches_other_devices(db):
    first = sync(db, 'device-a', [item(0)])
    sync(db, 'device-b', [{**ep(0), 'changedAt': NOW + 1, 'deleted': True}], since=first['cursor'], client_time=NOW + 1,
         now=NOW + 1)
    result = sync(db, 'device-a', since=first['cursor'], now=NOW + 2, client_time=NOW + 2)
    assert [(e['episodeId'], e['deleted']) for e in result['progress']] == [('a1b2c3d4e5f0', True)]
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1) is None


def test_unknown_feed_and_episode_are_skipped_not_rejected(db):
    result = sync(db, 'device-a', [{**item(0), 'slug': 'missing'}, {**item(0), 'episodeId': 'nope'}, item(1)])
    assert [s['reason'] for s in result['skipped']] == ['unknown feed', 'unknown episode']
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f1', profile_id=1)


def test_more_than_500_items_is_rejected():
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'progress': [item()] * 501})
    assert validate_request({'deviceId': 'd', 'clientTime': NOW, 'progress': [item()] * 500})


@pytest.mark.parametrize('body', [
    [], {'clientTime': NOW}, {'deviceId': '', 'clientTime': NOW}, {'deviceId': 'x' * 65, 'clientTime': NOW},
    {'deviceId': 'd'}, {'deviceId': 'd', 'clientTime': 'now'}, {'deviceId': 'd', 'clientTime': NOW, 'since': -1},
    {'deviceId': 'd', 'clientTime': NOW, 'progress': {}},
    {'deviceId': 'd', 'clientTime': NOW, 'progress': [item(position=-1.0)]},
    {'deviceId': 'd', 'clientTime': NOW, 'progress': [{**item(), 'played': 'yes'}]},
    {'deviceId': 'd', 'clientTime': NOW, 'progress': [{**item(), 'positionSeconds': '5'}]},
    {'deviceId': 'd', 'clientTime': NOW, 'upNext': {'changedAt': NOW, 'items': [{'slug': 'a'}]}},
])
def test_invalid_requests_raise(body):
    with pytest.raises(ValueError):
        validate_request(body)


def test_paging_returns_hasMore_and_a_cursor_to_continue(db, monkeypatch):
    monkeypatch.setattr(listening_sync, 'PAGE_SIZE', 2)
    sync(db, 'device-a', [item(0), item(1), item(2)])
    page = sync(db, 'device-b')
    assert page['hasMore'] is True and len(page['progress']) == 2
    last = sync(db, 'device-b', since=page['cursor'])
    assert last['hasMore'] is False and len(last['progress']) == 1
    assert {e['episodeId'] for e in page['progress'] + last['progress']} == {
        'a1b2c3d4e5f0', 'a1b2c3d4e5f1', 'a1b2c3d4e5f2'}


def test_up_next_replaces_the_whole_list_in_order_and_resolves_titles(db):
    sync(db, 'device-a', up_next={'changedAt': NOW - 1000, 'items': [ep(2), ep(0), ep(1)]})
    sync(db, 'device-b', up_next={'changedAt': NOW, 'items': [ep(1), ep(0)]})
    sync(db, 'device-c', up_next={'changedAt': NOW - 5000, 'items': [ep(2)]})
    listing = db.get_listening_up_next(profile_id=1)
    assert [i['episodeId'] for i in listing['items']] == ['a1b2c3d4e5f1', 'a1b2c3d4e5f0']
    assert listing['items'][0]['title'] == 'Episode 1' and listing['items'][0]['podcastTitle'] == 'Example Podcast'
    assert listing['changedAt'] == NOW


def test_up_next_reaches_other_devices_but_not_the_writer(db):
    wrote = sync(db, 'device-a', up_next={'changedAt': NOW, 'items': [ep(0)]})
    assert 'upNext' not in wrote
    other = sync(db, 'device-b')
    assert [i['episodeId'] for i in other['upNext']['items']] == ['a1b2c3d4e5f0']
    assert 'upNext' not in sync(db, 'device-b', since=other['cursor'])


def test_stale_flags_a_changed_processed_version(db):
    sync(db, 'device-a', [item(0, processedVersion=0), item(1, processedVersion=3), item(2)])
    db.upsert_episode('example-podcast', 'a1b2c3d4e5f0', processed_version=1)
    entries = {e['episodeId']: e for e in sync(db, 'device-b')['progress']}
    assert entries['a1b2c3d4e5f0']['stale'] is True and entries['a1b2c3d4e5f0']['currentProcessedVersion'] == 1
    assert entries['a1b2c3d4e5f1']['stale'] is True
    assert entries['a1b2c3d4e5f2']['stale'] is False and entries['a1b2c3d4e5f2']['processedVersion'] == 0


def test_a_failure_mid_request_rolls_everything_back(db, monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError('disk full')

    monkeypatch.setattr(db, 'listening_replace_up_next', boom)
    with pytest.raises(RuntimeError):
        sync(db, 'device-a', [item(0), item(1)], up_next={'changedAt': NOW, 'items': [ep(0)]})
    conn = db.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM listening_progress').fetchone()[0] == 0
    assert db.listening_seq(conn) == 0


def test_deleting_a_podcast_removes_progress_and_up_next_and_bumps_the_list(db):
    db.create_podcast('other-podcast', 'https://example.com/b.xml', 'Other')
    db.upsert_episode('other-podcast', 'a1b2c3d4e5f9', title='Other episode')
    other = {'slug': 'other-podcast', 'episodeId': 'a1b2c3d4e5f9'}
    sync(db, 'device-a', [item(0), {**other, 'positionSeconds': 1.0, 'played': False, 'changedAt': NOW}],
         up_next={'changedAt': NOW, 'items': [ep(0), other]})
    before = db.listening_up_next_state(db.get_connection(), profile_id=1)['seq']
    db.delete_podcast('example-podcast')
    conn = db.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM listening_progress').fetchone()[0] == 1
    assert [i['slug'] for i in db.get_listening_up_next(profile_id=1)['items']] == ['other-podcast']
    assert db.listening_up_next_state(conn, profile_id=1)['seq'] > before


def test_clear_for_a_slug_writes_tombstones_and_keeps_up_next(db):
    first = sync(db, 'device-a', [item(0), item(1)], up_next={'changedAt': NOW, 'items': [ep(0)]})
    assert db.listening_clear(NOW + 10, 'example-podcast', profile_id=1) == 2
    assert [i['episodeId'] for i in db.get_listening_up_next(profile_id=1)['items']] == ['a1b2c3d4e5f0']
    result = sync(db, 'device-a', since=first['cursor'], now=NOW + 20, client_time=NOW + 20)
    assert [e['deleted'] for e in result['progress']] == [True, True]


def test_clear_everything_empties_up_next_and_tells_devices(db):
    first = sync(db, 'device-a', [item(0)], up_next={'changedAt': NOW, 'items': [ep(0)]})
    db.listening_clear(NOW + 10, profile_id=1)
    assert db.get_listening_up_next(profile_id=1)['items'] == []
    result = sync(db, 'device-b', since=first['cursor'] - 1, now=NOW + 20, client_time=NOW + 20)
    assert result['upNext']['items'] == []


def test_a_deleted_entry_stays_deleted_when_an_older_change_arrives_much_later(db):
    sync(db, 'device-a', [item(0, at=NOW)])
    db.listening_clear(NOW + 10, 'example-podcast', profile_id=1)
    later = NOW + 5 * 365 * 24 * 3600 * 1000
    sync(db, 'device-b', [item(0, 99.0, at=NOW + 5)], now=later, client_time=later)
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1) is None
    assert db.get_connection().execute('SELECT deleted FROM listening_progress').fetchone()[0] == 1


def test_a_deleted_feed_leaves_no_tombstones_and_later_pushes_are_skipped(db):
    sync(db, 'device-a', [item(0)])
    db.delete_podcast('example-podcast')
    result = sync(db, 'device-b', [item(0)])
    assert [s['reason'] for s in result['skipped']] == ['unknown feed']
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_progress').fetchone()[0] == 0


def test_an_up_next_list_with_nothing_resolvable_keeps_the_stored_list(db):
    sync(db, 'device-a', up_next={'changedAt': NOW, 'items': [ep(0), ep(1)]})
    seq = db.listening_up_next_state(db.get_connection(), profile_id=1)['seq']
    gone = {'slug': 'missing', 'episodeId': 'nope'}
    result = sync(db, 'device-b', up_next={'changedAt': NOW + 5, 'items': [gone]}, now=NOW + 5, client_time=NOW + 5)
    assert [s['reason'] for s in result['skipped']] == ['unknown feed']
    assert [i['episodeId'] for i in db.get_listening_up_next(profile_id=1)['items']] == ['a1b2c3d4e5f0', 'a1b2c3d4e5f1']
    assert db.listening_up_next_state(db.get_connection(), profile_id=1)['seq'] == seq


def test_an_empty_up_next_list_still_clears(db):
    sync(db, 'device-a', up_next={'changedAt': NOW, 'items': [ep(0)]})
    sync(db, 'device-b', up_next={'changedAt': NOW + 5, 'items': []}, now=NOW + 5, client_time=NOW + 5)
    assert db.get_listening_up_next(profile_id=1)['items'] == []


def test_a_partly_resolved_up_next_list_stores_the_resolved_items_in_order(db):
    gone = {'slug': 'missing', 'episodeId': 'nope'}
    result = sync(db, 'device-a', up_next={'changedAt': NOW, 'items': [ep(2), gone, ep(0)]})
    assert len(result['skipped']) == 1
    assert [i['episodeId'] for i in db.get_listening_up_next(profile_id=1)['items']] == ['a1b2c3d4e5f2', 'a1b2c3d4e5f0']


def test_a_device_clock_far_ahead_never_yields_a_negative_time(db):
    sync(db, 'device-a', [item(0, at=1000)], client_time=1000 + 10 ** 13, now=NOW)
    row = db.get_connection().execute('SELECT changed_at FROM listening_progress').fetchone()
    assert row[0] == 0


@pytest.mark.parametrize('bad', [float('nan'), float('inf'), float('-inf'), -1])
@pytest.mark.parametrize('field', ['positionSeconds', 'durationSeconds', 'changedAt'])
def test_non_finite_or_negative_progress_numbers_are_rejected(field, bad):
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'progress': [{**item(), field: bad}]})


@pytest.mark.parametrize('field', ['clientTime', 'since'])
@pytest.mark.parametrize('bad', [float('nan'), float('inf'), -1])
def test_non_finite_or_negative_top_level_numbers_are_rejected(field, bad):
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'since': 0, field: bad})


def test_slug_and_episode_id_are_capped_at_255_characters():
    ok = {**item(), 'slug': 's' * 255, 'episodeId': 'e' * 255}
    assert validate_request({'deviceId': 'd', 'clientTime': NOW, 'progress': [ok]})
    for field in ('slug', 'episodeId'):
        with pytest.raises(ValueError):
            validate_request({'deviceId': 'd', 'clientTime': NOW, 'progress': [{**ok, field: 'x' * 256}]})
    bad_ref = {**ep(), 'slug': 'x' * 256}
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'upNext': {'changedAt': NOW, 'items': [bad_ref]}})


def test_two_entries_for_one_episode_with_equal_changed_at_take_one_sequence_number(db):
    sync(db, 'device-a', [item(0, 10.0), item(0, 20.0)])
    conn = db.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM listening_progress').fetchone()[0] == 1
    assert db.listening_seq(conn) == 1
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)['positionSeconds'] == 20.0


def test_an_episode_row_that_leaves_keeps_its_progress(db):
    sync(db, 'device-a', [item(0)])
    conn = db.get_connection()
    conn.execute("DELETE FROM episodes WHERE episode_id = 'a1b2c3d4e5f0'")
    conn.commit()
    assert conn.execute('SELECT COUNT(*) FROM listening_progress').fetchone()[0] == 1


@pytest.mark.parametrize('after', [0, 1, 250, 499, 500, 501, 502])
def test_up_next_is_delivered_once_across_pages_wherever_it_falls(db, after):
    total = 502
    for number in range(3, total):
        db.upsert_episode('example-podcast', f'a1b2c3d4{number:04d}', title=f'Episode {number}')
    refs = [ep(n) if n < 3 else {'slug': 'example-podcast', 'episodeId': f'a1b2c3d4{n:04d}'} for n in range(total)]
    entries = [{**ref, 'positionSeconds': 5.0, 'played': False, 'changedAt': NOW} for ref in refs]
    for start in range(0, after, 500):
        sync(db, 'writer', entries[start:min(start + 500, after)])
    sync(db, 'writer', up_next={'changedAt': NOW, 'items': [refs[0]]})
    for start in range(after, total, 500):
        sync(db, 'writer', entries[start:start + 500])
    delivered, up_next_deliveries, since = [], [], 0
    for _ in range(5):
        page = sync(db, 'reader', since=since)
        delivered += [e['episodeId'] for e in page['progress']]
        up_next_deliveries += [page['upNext']] if 'upNext' in page else []
        since = page['cursor']
        if not page['hasMore']:
            break
    assert sorted(delivered) == sorted(r['episodeId'] for r in refs)
    assert [[i['episodeId'] for i in u['items']] for u in up_next_deliveries] == [[refs[0]['episodeId']]]


class CountingConn:
    """Counts the calls that reach SQLite; one executemany is one call."""

    def __init__(self, conn, calls):
        self._conn, self._calls = conn, calls

    def execute(self, sql, *args):
        self._calls.append(sql)
        return self._conn.execute(sql, *args)

    def executemany(self, sql, *args):
        self._calls.append(sql)
        return self._conn.executemany(sql, *args)


def test_a_500_entry_sync_takes_a_handful_of_statements(db, monkeypatch):
    for number in range(3, 500):
        db.upsert_episode('example-podcast', f'a1b2c3d4{number:04d}', title=f'Episode {number}')
    refs = [ep(n) if n < 3 else {'slug': 'example-podcast', 'episodeId': f'a1b2c3d4{n:04d}'} for n in range(500)]
    calls, real = [], db.transaction

    @contextmanager
    def counted(**kwargs):
        with real(**kwargs) as conn:
            yield CountingConn(conn, calls)

    monkeypatch.setattr(db, 'transaction', counted)
    sync(db, 'device-a', [{**ref, 'positionSeconds': 1.0, 'played': False, 'changedAt': NOW} for ref in refs])
    assert 0 < len(calls) < 20
    seqs = [r['seq'] for r in db.get_connection().execute('SELECT seq FROM listening_progress ORDER BY seq')]
    assert seqs == list(range(1, 501))


def test_pull_false_applies_the_changes_and_returns_only_the_cursor_and_skips(db):
    sync(db, 'device-b', [item(1, 7.0)])
    body = {'deviceId': 'device-a', 'clientTime': NOW, 'since': 1, 'pull': False,
            'progress': [item(0, 44.0), {**item(2), 'slug': 'missing'}]}
    quiet = listening_sync.sync(db, validate_request(body), NOW, profile_id=1)
    assert set(quiet) == {'cursor', 'serverTime', 'skipped', 'libraryId'}
    assert quiet['cursor'] == 1 and [s['reason'] for s in quiet['skipped']] == ['unknown feed']
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)['positionSeconds'] == 44.0
    assert [e['episodeId'] for e in sync(db, 'device-c')['progress']] == ['a1b2c3d4e5f1', 'a1b2c3d4e5f0']


def test_pull_must_be_a_boolean():
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'pull': 'no'})


def test_the_clear_wins_over_a_change_stored_later_than_its_clock(db):
    sync(db, 'zzz-device', [item(0, 5.0, NOW + 5000)], now=NOW + 5000, client_time=NOW + 5000)
    assert db.listening_clear(NOW, 'example-podcast', profile_id=1) == 1
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1) is None


def test_the_same_episode_twice_in_one_request_keeps_the_newer_with_one_seq(db):
    sync(db, 'device-a', [item(0, 1.0, NOW - 5), item(0, 2.0, NOW), item(0, 3.0, NOW - 9)])
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0', profile_id=1)['positionSeconds'] == 2.0
    assert db.listening_seq(db.get_connection()) == 1


def day(device='5be0', date='2026-12-25', slug='example-podcast', **counters):
    return {'deviceId': device, 'day': date, 'slug': slug, **counters}


def stats(cursor=0, *days):
    return {'cursor': cursor, 'days': list(days)}


def shared(kind='star', ident='example-podcast/a1b2c3d4e5f6', value=None, at=NOW, **extra):
    return {'kind': kind, 'id': ident, 'value': value, 'changedAt': at, **extra}


def batch(cursor=0, *entries):
    return {'cursor': cursor, 'items': list(entries)}


def plain_row_count(db, table):
    return db.get_connection().execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]  # noqa: S608


def test_a_request_without_the_new_fields_gets_the_old_response_plus_the_library_id(db):
    result = sync(db, 'device-a', [item(0)])
    assert set(result) == {'cursor', 'serverTime', 'hasMore', 'skipped', 'progress', 'libraryId'}
    assert 'statistics' not in result and 'items' not in result


def test_the_library_id_is_stable_and_replaced_by_a_clear_of_everything(db):
    first = sync(db, 'device-a')['libraryId']
    assert sync(db, 'device-b')['libraryId'] == first and len(first) >= 16
    db.listening_clear(NOW, 'example-podcast', profile_id=1)
    assert sync(db, 'device-a')['libraryId'] == first
    db.listening_clear(NOW + 1, profile_id=1)
    assert sync(db, 'device-a')['libraryId'] != first


def test_the_library_id_is_stored_on_the_profile(db):
    library_id = sync(db)['libraryId']
    stored = db.get_connection().execute("SELECT listening_library_id FROM profiles WHERE id = 1").fetchone()
    assert stored['listening_library_id'] == library_id


def test_progress_entries_carry_titles_and_null_when_the_episode_is_gone(db):
    sync(db, 'device-a', [item(0), item(1)])
    conn = db.get_connection()
    conn.execute("DELETE FROM episodes WHERE episode_id = 'a1b2c3d4e5f1'")
    conn.commit()
    entries = {e['episodeId']: e for e in sync(db, 'device-b')['progress']}
    assert entries['a1b2c3d4e5f0']['title'] == 'Episode 0'
    assert entries['a1b2c3d4e5f0']['podcastTitle'] == 'Example Podcast'
    assert entries['a1b2c3d4e5f1']['title'] is None and entries['a1b2c3d4e5f1']['podcastTitle'] == 'Example Podcast'


def test_progress_titles_cost_no_extra_statements_per_entry(db, monkeypatch):
    sync(db, 'device-a', [item(0), item(1), item(2)])
    calls, real = [], db.transaction

    @contextmanager
    def counted(**kwargs):
        with real(**kwargs) as conn:
            yield CountingConn(conn, calls)

    monkeypatch.setattr(db, 'transaction', counted)
    sync(db, 'device-b')
    assert len(calls) < 10


def test_statistics_take_the_larger_of_each_counter(db):
    sync(db, 'device-a', statistics=stats(0, day(listened=100, savedBySpeed=20, skipped=5)))
    sync(db, 'device-a', statistics=stats(0, day(listened=50, savedBySpeed=40, savedByAdCuts=7)))
    row = dict(db.get_connection().execute('SELECT * FROM listening_statistics').fetchone())
    assert (row['listened'], row['saved_by_speed'], row['skipped'], row['saved_by_ad_cuts'],
            row['saved_by_trimming']) == (100, 40, 5, 7, 0)


def test_a_repeated_statistics_request_changes_nothing_and_keeps_the_cursor(db):
    first = sync(db, 'device-a', statistics=stats(0, day(listened=100)))['statistics']
    again = sync(db, 'device-a', statistics=stats(first['cursor'], day(listened=100), day(listened=60)))['statistics']
    assert again == {'cursor': first['cursor'], 'days': [], 'hasMore': False}
    assert plain_row_count(db, 'listening_statistics') == 1


def test_an_unchanged_row_keeps_its_seq_and_each_block_cursor_is_its_own_tables_top(db):
    sync(db, 'device-a', statistics=stats(0, day(listened=100), day(date='2026-12-24', listened=5)))
    sync(db, 'device-a', items=batch(0, shared(value=1)))
    def seqs():
        return {r['day']: r['seq'] for r in db.get_connection().execute('SELECT day, seq FROM listening_statistics')}

    before = seqs()
    reply = sync(db, 'device-a', statistics=stats(0, day(listened=100), day(date='2026-12-24', listened=9)),
                 items=batch(0, shared(value=1)))
    after = seqs()
    assert after['2026-12-25'] == before['2026-12-25'] and after['2026-12-24'] > before['2026-12-24']
    assert reply['statistics']['cursor'] == max(after.values())
    assert reply['items']['cursor'] == db.get_connection().execute('SELECT MAX(seq) FROM listening_items').fetchone()[0]


def test_a_grown_counter_advances_the_cursor_and_reaches_other_devices(db):
    first = sync(db, 'device-a', statistics=stats(0, day(listened=100)))['statistics']
    grown = sync(db, 'device-a', statistics=stats(first['cursor'], day(listened=130)))['statistics']
    assert grown['cursor'] > first['cursor']
    seen = sync(db, 'device-b', statistics=stats(first['cursor']))['statistics']
    assert [d['listened'] for d in seen['days']] == [130] and seen['cursor'] == grown['cursor']


def test_the_statistics_cursor_is_independent_so_a_late_client_gets_older_days(db):
    sync(db, 'device-a', [item(0)], statistics=stats(0, day(listened=10), day(date='2026-12-24', listened=20)))
    late = sync(db, 'device-b', since=1, statistics=stats(0))
    assert late['progress'] == [] and len(late['statistics']['days']) == 2
    assert late['statistics']['cursor'] == 3 and late['statistics']['hasMore'] is False


def test_an_empty_statistics_pull_returns_a_cursor(db):
    result = sync(db, 'device-a', statistics=stats(0))
    assert result['statistics'] == {'cursor': 0, 'days': [], 'hasMore': False}


def test_two_devices_on_one_day_and_slug_are_separate_rows(db):
    sync(db, 'device-a', statistics=stats(0, day('dev-1', listened=10), day('dev-2', listened=30)))
    assert plain_row_count(db, 'listening_statistics') == 2
    seen = sync(db, 'device-c', statistics=stats(0))['statistics']['days']
    assert {(d['deviceId'], d['listened']) for d in seen} == {('dev-1', 10), ('dev-2', 30)}


def test_statistics_are_paged_with_has_more(db, monkeypatch):
    monkeypatch.setattr(listening_sync, 'PAGE_SIZE', 2)
    sync(db, 'device-a', statistics=stats(0, *[day(date=f'2026-12-{n:02d}', listened=n) for n in range(1, 6)]))
    seen, cursor = [], 0
    for _ in range(5):
        page = sync(db, 'device-b', statistics=stats(cursor))['statistics']
        seen += [d['day'] for d in page['days']]
        cursor = page['cursor']
        if not page['hasMore']:
            break
    assert seen == [f'2026-12-{n:02d}' for n in range(1, 6)] and page['hasMore'] is False


def test_statistics_survive_deleting_the_feed(db):
    sync(db, 'device-a', statistics=stats(0, day(listened=10)))
    db.delete_podcast('example-podcast')
    assert plain_row_count(db, 'listening_statistics') == 1


def test_500_statistics_days_pass_and_501_do_not():
    days = [day(date=f'2026-{1 + n // 28:02d}-{1 + n % 28:02d}') for n in range(501)]
    assert validate_request({'deviceId': 'd', 'clientTime': NOW, 'statistics': stats(0, *days[:500])})
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'statistics': stats(0, *days)})


@pytest.mark.parametrize('bad', [
    day(date='2026-1-5'), day(date='26-12-25'), day(date='2026-12-25T00:00'), day(date=20261225),
    day(listened=-1), day(listened=1.5), day(listened='5'), day(listened=True), day(skipped=2 ** 60),
    day(device=''), day(device='x' * 65), day(slug=''), day(slug='x' * 256), 'day',
])
def test_invalid_statistics_days_raise(bad):
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'statistics': stats(0, bad)})


@pytest.mark.parametrize('block', [[], {'cursor': -1}, {'cursor': 'x'}, {'days': {}}])
def test_invalid_statistics_blocks_raise(block):
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'statistics': block})


def test_missing_counters_default_to_zero(db):
    sync(db, 'device-a', statistics=stats(0, day()))
    assert dict(db.get_connection().execute('SELECT listened, skipped FROM listening_statistics').fetchone()) == {
        'listened': 0, 'skipped': 0}


def test_the_newest_shared_item_wins_in_either_order(db):
    sync(db, 'device-a', items=batch(0, shared(value={'n': 1}, at=NOW - 5000)))
    sync(db, 'device-b', items=batch(0, shared(value={'n': 2}, at=NOW - 1000)))
    sync(db, 'device-c', items=batch(0, shared(value={'n': 0}, at=NOW - 9000)))
    seen = sync(db, 'device-d', items=batch(0))['items']['items']
    assert [(i['value'], i['deviceId']) for i in seen] == [({'n': 2}, 'device-b')]


def test_a_skewed_clock_is_corrected_for_shared_items(db):
    sync(db, 'fast', items=batch(0, shared(value=1, at=NOW + 10 * MINUTE - 2 * MINUTE)), client_time=NOW + 10 * MINUTE)
    sync(db, 'slow', items=batch(0, shared(value=2, at=NOW - 10 * MINUTE - MINUTE)), client_time=NOW - 10 * MINUTE)
    row = db.get_connection().execute('SELECT value, changed_at FROM listening_items').fetchone()
    assert (row['value'], row['changed_at']) == ('2', NOW - MINUTE)


def test_a_null_value_is_a_tombstone_other_devices_receive_and_a_newer_value_revives(db):
    first = sync(db, 'device-a', items=batch(0, shared(value={'a': 1}, at=NOW)), now=NOW)['items']
    sync(db, 'device-b', items=batch(0, shared(value=None, at=NOW + 1)), now=NOW + 1, client_time=NOW + 1)
    seen = sync(db, 'device-a', items=batch(first['cursor']), now=NOW + 2, client_time=NOW + 2)['items']
    assert [(i['value'], i['changedAt']) for i in seen['items']] == [(None, NOW + 1)]
    assert plain_row_count(db, 'listening_items') == 1
    sync(db, 'device-a', items=batch(0, shared(value=[1, 2], at=NOW + 3)), now=NOW + 3, client_time=NOW + 3)
    revived = sync(db, 'device-b', items=batch(0), now=NOW + 4, client_time=NOW + 4)['items']['items']
    assert [i['value'] for i in revived] == [[1, 2]]


def test_the_server_stores_any_json_value_unchanged(db):
    value = {'a': [1, 2.5, None, True, 'x'], 'b': {'c': 'caf\u00e9'}}
    sync(db, 'device-a', items=batch(0, shared(value=value), shared(ident='s', value='plain'), shared(ident='n', value=0)))
    seen = {i['id']: i['value'] for i in sync(db, 'device-b', items=batch(0))['items']['items']}
    assert seen == {'example-podcast/a1b2c3d4e5f6': value, 's': 'plain', 'n': 0}


def test_a_repeated_shared_item_keeps_the_cursor(db):
    first = sync(db, 'device-a', items=batch(0, shared(value=1)))['items']
    again = sync(db, 'device-a', items=batch(first['cursor'], shared(value=1)))['items']
    assert again['cursor'] == first['cursor']


def test_shared_item_value_size_at_and_over_the_limit():
    at_limit = 'x' * (listening_sync.MAX_VALUE_BYTES - 2)
    assert len(json.dumps(at_limit).encode()) == listening_sync.MAX_VALUE_BYTES
    assert validate_request({'deviceId': 'd', 'clientTime': NOW, 'items': batch(0, shared(value=at_limit))})
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'items': batch(0, shared(value=at_limit + 'x'))})


def test_shared_item_size_counts_encoded_bytes_not_characters():
    wide = '\u00e9' * (listening_sync.MAX_VALUE_BYTES // 2)
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'items': batch(0, shared(value=wide))})


def test_500_shared_items_pass_and_501_do_not():
    entries = [shared(ident=f'id-{n}') for n in range(501)]
    assert validate_request({'deviceId': 'd', 'clientTime': NOW, 'items': batch(0, *entries[:500])})
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'items': batch(0, *entries)})


@pytest.mark.parametrize('bad', [
    shared(kind=''), shared(kind='Star'), shared(kind='a' * 65), shared(kind='a b'), shared(kind=5),
    shared(ident=''), shared(ident='i' * 513), shared(ident=7), shared(at=-1), shared(at='now'),
    {'kind': 'star', 'id': 'x', 'changedAt': NOW}, 'item',
])
def test_invalid_shared_items_raise(bad):
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'items': batch(0, bad)})


def test_kind_and_id_limits_accept_the_edges():
    entry = shared(kind='a-z_0' * 12 + 'abcd', ident='i' * 512)
    assert len(entry['kind']) == 64
    assert validate_request({'deviceId': 'd', 'clientTime': NOW, 'items': batch(0, entry)})


def test_shared_items_are_paged_by_count(db, monkeypatch):
    monkeypatch.setattr(listening_sync, 'PAGE_SIZE', 2)
    sync(db, 'device-a', items=batch(0, *[shared(ident=f'id-{n}', value=n) for n in range(5)]))
    seen, cursor = [], 0
    for _ in range(5):
        page = sync(db, 'device-b', items=batch(cursor))['items']
        seen += [i['id'] for i in page['items']]
        cursor = page['cursor']
        if not page['hasMore']:
            break
    assert seen == [f'id-{n}' for n in range(5)]


def test_shared_items_are_paged_by_encoded_size(db, monkeypatch):
    monkeypatch.setattr(listening_sync, 'PAGE_VALUE_BYTES', 1000)
    big = 'x' * 400
    sync(db, 'device-a', items=batch(0, *[shared(ident=f'id-{n}', value=big) for n in range(5)]))
    first = sync(db, 'device-b', items=batch(0))['items']
    assert len(first['items']) == 2 and first['hasMore'] is True
    seen, cursor = [], 0
    for _ in range(6):
        page = sync(db, 'device-b', items=batch(cursor))['items']
        seen += [i['id'] for i in page['items']]
        cursor = page['cursor']
        if not page['hasMore']:
            break
    assert seen == [f'id-{n}' for n in range(5)]


def test_one_value_over_the_page_size_is_still_delivered(db, monkeypatch):
    monkeypatch.setattr(listening_sync, 'PAGE_VALUE_BYTES', 10)
    sync(db, 'device-a', items=batch(0, shared(value='x' * 100)))
    page = sync(db, 'device-b', items=batch(0))['items']
    assert len(page['items']) == 1 and page['hasMore'] is False


def test_clearing_everything_empties_statistics_and_items(db):
    sync(db, 'device-a', statistics=stats(0, day(listened=5)), items=batch(0, shared(value=1)))
    db.listening_clear(NOW + 1, profile_id=1)
    assert plain_row_count(db, 'listening_statistics') == 0 and plain_row_count(db, 'listening_items') == 0


def test_clearing_one_feed_keeps_statistics_and_items(db):
    sync(db, 'device-a', statistics=stats(0, day(listened=5)), items=batch(0, shared(value=1)))
    db.listening_clear(NOW + 1, 'example-podcast', profile_id=1)
    assert plain_row_count(db, 'listening_statistics') == 1 and plain_row_count(db, 'listening_items') == 1


def test_a_cursor_from_before_a_wipe_restarts_from_zero(db):
    sync(db, 'device-a', statistics=stats(0, day(listened=5)))
    db.listening_clear(NOW + 1, profile_id=1)
    sync(db, 'device-a', statistics=stats(0, day(date='2026-12-01', listened=9)))
    page = sync(db, 'device-b', statistics=stats(99))['statistics']
    assert [d['day'] for d in page['days']] == ['2026-12-01']


def test_the_migration_adds_the_new_tables_to_an_existing_database(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    old = Database(data_dir=str(tmp_path))
    conn = old.get_connection()
    for table in ('listening_statistics', 'listening_items'):
        conn.execute(f'DROP TABLE {table}')
    conn.commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    assert {'listening_statistics', 'listening_items'} <= tables(upgraded)
    Database._instance = None  # type: ignore[attr-defined]


def test_a_500_day_statistics_sync_takes_a_handful_of_statements(db, monkeypatch):
    calls, real = [], db.transaction

    @contextmanager
    def counted(**kwargs):
        with real(**kwargs) as conn:
            yield CountingConn(conn, calls)

    monkeypatch.setattr(db, 'transaction', counted)
    days = [day(date=f'2026-{1 + n // 28:02d}-{1 + n % 28:02d}', listened=n + 1) for n in range(500)]
    sync(db, 'device-a', statistics=stats(0, *days))
    assert 0 < len(calls) < 20
    assert plain_row_count(db, 'listening_statistics') == 500


def test_a_500_item_sync_takes_a_handful_of_statements(db, monkeypatch):
    calls, real = [], db.transaction

    @contextmanager
    def counted(**kwargs):
        with real(**kwargs) as conn:
            yield CountingConn(conn, calls)

    monkeypatch.setattr(db, 'transaction', counted)
    sync(db, 'device-a', items=batch(0, *[shared(ident=f'id-{n}', value={'n': n}) for n in range(500)]))
    assert 0 < len(calls) < 20
    assert plain_row_count(db, 'listening_items') == 500


NON_FINITE = ['NaN', 'Infinity', '-Infinity', '1e999']


def nested(levels, leaf=None):
    value = leaf
    for _ in range(levels):
        value = [value]
    return value


@pytest.mark.parametrize('token', NON_FINITE)
def test_a_non_finite_number_in_an_item_value_is_refused(token):
    for text in (token, f'[{token}]', f'{{"a": [1, {{"b": {token}}}]}}'):
        entry = {'kind': 'star', 'id': 'x', 'value': json.loads(text), 'changedAt': NOW}
        with pytest.raises(ValueError):
            listening_sync.validate_shared_item(entry)


def test_counters_and_times_must_be_whole_numbers():
    base = {'deviceId': 'd', 'day': '2026-12-25', 'slug': 's'}
    for bad in (1.5, float('nan'), float('inf'), True):
        with pytest.raises(ValueError):
            listening_sync.validate_stat_day({**base, 'listened': bad})
        with pytest.raises(ValueError):
            listening_sync.validate_shared_item({'kind': 'star', 'id': 'x', 'value': 1, 'changedAt': bad})
        with pytest.raises(ValueError):
            validate_request({'deviceId': 'd', 'clientTime': bad})


def test_item_values_nest_at_most_64_levels():
    deep = {'kind': 'star', 'id': 'x', 'value': nested(64), 'changedAt': NOW}
    assert json.loads(listening_sync.validate_shared_item(deep)['value']) == nested(64)
    assert listening_sync.validate_shared_item({**deep, 'value': {'a': nested(63)}})
    for levels in (65, 5000):
        with pytest.raises(ValueError):
            listening_sync.validate_shared_item({**deep, 'value': nested(levels)})
    with pytest.raises(ValueError):
        listening_sync.validate_shared_item({**deep, 'value': {'a': nested(64)}})


def test_item_row_quota_rejects_a_new_item_and_applies_nothing_but_allows_replace_and_delete(db, monkeypatch):
    monkeypatch.setattr(listening_sync, 'MAX_ITEM_ROWS', 2)
    sync(db, items=batch(0, shared(ident='a', value=1), shared(ident='b', value=2)))
    with pytest.raises(listening_sync.QuotaError):
        sync(db, progress=[item(0)], statistics=stats(0, day(listened=5)),
             items=batch(0, shared(ident='c', value=3)))
    assert plain_row_count(db, 'listening_progress') == plain_row_count(db, 'listening_statistics') == 0
    assert plain_row_count(db, 'listening_items') == 2
    sync(db, items=batch(0, shared(ident='a', value=9, at=NOW + 1)))
    sync(db, items=batch(0, shared(ident='b', value=None, at=NOW + 1)))
    sync(db, items=batch(0, shared(ident='c', value=3)))
    live = db.get_connection().execute('SELECT id FROM listening_items WHERE value IS NOT NULL ORDER BY id').fetchall()
    assert [r['id'] for r in live] == ['a', 'c']


def test_item_byte_quota_rejects_growth_but_allows_shrinking_while_over(db, monkeypatch):
    sync(db, items=batch(0, shared(ident='a', value='x' * 50)))
    db.set_setting('client_item_bytes_per_profile', '20')
    with pytest.raises(listening_sync.QuotaError):
        sync(db, items=batch(0, shared(ident='b', value='y')))
    with pytest.raises(listening_sync.QuotaError):
        sync(db, items=batch(0, shared(ident='a', value='x' * 60, at=NOW + 1)))
    sync(db, items=batch(0, shared(ident='a', value='x' * 40, at=NOW + 1)))
    sync(db, items=batch(0, shared(ident='a', value=None, at=NOW + 2)))
    sync(db, items=batch(0, shared(ident='b', value='y')))


def test_statistics_row_quota_refuses_new_days_lists_them_and_saves_the_rest(db, monkeypatch):
    db.set_setting('client_statistics_rows_per_profile', '1')
    assert 'statisticsRejected' not in sync(db, statistics=stats(0, day(listened=5)))
    reply = sync(db, progress=[item(0)], statistics=stats(
        0, day(date='2026-12-24', listened=1), day(listened=9), day(date='2026-12-23', listened=1)))
    assert reply['statisticsRejected'] == {'days': [0, 2]}
    assert plain_row_count(db, 'listening_progress') == 1
    assert db.get_connection().execute('SELECT listened FROM listening_statistics').fetchone()[0] == 9
    assert plain_row_count(db, 'listening_statistics') == 1
    assert sync(db, statistics=stats(0, day(date='2026-12-24', listened=1)), pull=False)['statisticsRejected'] == {'days': [0]}
    assert 'statisticsRejected' not in sync(db, statistics=stats(0, day(listened=10)))


def test_item_total_row_quota_counts_tombstones_and_refuses_only_new_keys(db, monkeypatch):
    db.set_setting('client_items_per_profile', '2')
    sync(db, items=batch(0, shared(ident='a', value=1), shared(ident='b', value=None)))
    for entry in (shared(ident='c', value=3), shared(ident='c', value=None)):
        with pytest.raises(listening_sync.QuotaError):
            sync(db, progress=[item(0)], items=batch(0, entry))
    assert plain_row_count(db, 'listening_progress') == 0
    sync(db, items=batch(0, shared(ident='a', value=2, at=NOW + 1), shared(ident='b', value=5, at=NOW + 1)))
    sync(db, items=batch(0, shared(ident='a', value=None, at=NOW + 2), shared(ident='b', value=None, at=NOW + 2)))
    assert plain_row_count(db, 'listening_items') == 2


def stored_item(db, ident):
    row = db.get_connection().execute('SELECT value, changed_at FROM listening_items WHERE id = ?', (ident,)).fetchone()
    return None if row is None else (row['value'], row['changed_at'])


@pytest.mark.parametrize('losing', [None, 1])
def test_a_losing_shrink_or_delete_earns_no_credit_for_new_keys(db, monkeypatch, losing):
    db.set_setting('client_item_bytes_per_profile', '120')
    sync(db, now=NOW + 100, client_time=NOW + 100, items=batch(0, shared(ident='a', value='x' * 100, at=NOW + 10)))
    before = stored_item(db, 'a')
    with pytest.raises(listening_sync.QuotaError):
        sync(db, now=NOW + 100, client_time=NOW + 100, progress=[item(0)], items=batch(0, shared(ident='a', value=losing, at=NOW),
                                                 shared(ident='b', value='y' * 60)))
    assert stored_item(db, 'a') == before and stored_item(db, 'b') is None
    assert plain_row_count(db, 'listening_progress') == 0


def test_only_the_winner_of_duplicate_keys_in_a_request_counts(db, monkeypatch):
    db.set_setting('client_item_bytes_per_profile', '120')
    sync(db, now=NOW + 100, client_time=NOW + 100, items=batch(0, shared(ident='a', value='x' * 100, at=NOW + 10)))
    with pytest.raises(listening_sync.QuotaError):
        sync(db, now=NOW + 100, client_time=NOW + 100, items=batch(0, shared(ident='a', value=None, at=NOW), shared(ident='a', value=None, at=NOW + 5),
                             shared(ident='b', value='y' * 60)))
    sync(db, now=NOW + 100, client_time=NOW + 100, items=batch(0, shared(ident='a', value='x' * 100, at=NOW), shared(ident='a', value=None, at=NOW + 20),
                         shared(ident='b', value='y' * 60)))
    assert stored_item(db, 'a')[0] is None and stored_item(db, 'b') is not None


def test_duplicates_of_a_new_key_count_once(db, monkeypatch):
    db.set_setting('client_item_bytes_per_profile', '60')
    monkeypatch.setattr(listening_sync, 'MAX_ITEM_ROWS', 1)
    sync(db, items=batch(0, shared(ident='a', value='x' * 40, at=NOW), shared(ident='a', value='z' * 40, at=NOW + 1),
                         shared(ident='a', value='w' * 10, at=NOW + 2)))
    assert stored_item(db, 'a')[0] == json.dumps('w' * 10)


def test_a_winning_tombstone_frees_its_bytes_and_row_for_a_new_key(db, monkeypatch):
    db.set_setting('client_item_bytes_per_profile', '120')
    monkeypatch.setattr(listening_sync, 'MAX_ITEM_ROWS', 1)
    sync(db, items=batch(0, shared(ident='a', value='x' * 100)))
    sync(db, items=batch(0, shared(ident='b', value='y' * 100), shared(ident='a', value=None, at=NOW + 1)))
    assert stored_item(db, 'a')[0] is None and stored_item(db, 'b') is not None


def test_statistics_duplicates_of_a_new_day_count_once(db, monkeypatch):
    db.set_setting('client_statistics_rows_per_profile', '1')
    sync(db, statistics=stats(0, day(listened=1), day(listened=5)))
    assert plain_row_count(db, 'listening_statistics') == 1


@pytest.mark.parametrize('body', [
    {'deviceId': '\ud800'},
    {'progress': [item(0, slug='\ud800')]},
    {'progress': [item(0, episodeId='a\udfff')]},
    {'upNext': {'changedAt': NOW, 'items': [{**ep(), 'slug': '\ud800'}]}},
    {'statistics': {'days': [day(slug='\ud800')]}},
    {'items': {'items': [shared(ident='\ud800')]}},
])
def test_text_that_cannot_be_stored_is_rejected(body):
    with pytest.raises(ValueError, match='valid characters'):
        validate_request({'deviceId': 'd', 'clientTime': NOW, **body})


def test_an_emoji_in_an_item_id_is_stored(db):
    sync(db, 'device-a', items={'items': [shared(ident='mix \U0001F3A7', value=1)]})
    assert sync(db, 'device-b', items={})['items']['items'][0]['id'] == 'mix \U0001F3A7'


@pytest.mark.parametrize('bad', ['\ud800', ['a', {'b': '\udfff'}]])
def test_a_value_with_a_lone_surrogate_cannot_be_encoded(bad):
    with pytest.raises(ValueError, match='value cannot be encoded as JSON'):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'items': {'items': [shared(value=bad)]}})


def test_overflow_numbers_and_64bit_limits_are_rejected():
    huge_float = 10 ** 309
    over_int64 = (1 << 63)
    for body in (
        {'progress': [item(0, positionSeconds=huge_float)]},
        {'progress': [item(0, durationSeconds=huge_float)]},
        {'clientTime': over_int64},
        {'since': over_int64},
        {'progress': [item(0, changedAt=over_int64)]},
        {'progress': [item(0, processedVersion=over_int64)]},
        {'statistics': {'cursor': over_int64}},
        {'items': {'cursor': over_int64}},
    ):
        with pytest.raises(ValueError):
            validate_request({'deviceId': 'd', 'clientTime': NOW, **body})


def test_listening_totals_stay_synced_and_reseed_on_upgrade(db, tmp_path):
    conn = db.get_connection()
    sync(db, items=batch(0, shared(ident='a', value='abc'), shared(ident='b', value='defgh')),
         statistics=stats(0, day(listened=10)))
    assert db.listening_item_totals(conn, profile_id=1) == (2, 12, 2)
    assert db.listening_statistics_count(conn, profile_id=1) == 1
    sync(db, items=batch(0, shared(ident='a', value=None, at=NOW + 1)))
    assert db.listening_item_totals(conn, profile_id=1) == (1, 7, 2)
    conn.execute("DROP TRIGGER listening_totals_items_insert")
    conn.execute("DELETE FROM listening_totals")
    conn.commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(db.data_dir))
    assert upgraded.listening_item_totals(upgraded.get_connection(), profile_id=1) == (1, 7, 2)
    assert upgraded.listening_statistics_count(upgraded.get_connection(), profile_id=1) == 1


def test_listening_export_omits_unset_up_next(db):
    sync(db, progress=[item(0, position=30.0)])
    exported = db.listening_export(profile_id=1)
    assert 'upNext' not in exported


def test_identical_ties_do_not_burn_sequence_numbers(db):
    first = sync(db, progress=[item(0, position=30.0)], up_next={'changedAt': NOW, 'items': [ep(0)]},
                 statistics=stats(0, day(listened=10)))
    seq_after_first = db.listening_seq(db.get_connection())
    sync(db, progress=[item(0, position=30.0)], up_next={'changedAt': NOW, 'items': [ep(0)]},
         statistics=stats(0, day(listened=10)))
    assert db.listening_seq(db.get_connection()) == seq_after_first
    assert first['cursor'] == seq_after_first


def test_delete_episode_rows_tombstones_listening_progress_and_clears_up_next(db):
    class _NoopStorage:
        def cleanup_episode_files(self, *_args):
            pass

        def remove_episode_artwork(self, *_args):
            pass

    target = ep(0)
    sync(db, progress=[item(0, position=42.0)], up_next={'changedAt': NOW + 5000, 'items': [target]})
    before_state = db.listening_up_next_state(db.get_connection(), profile_id=1)
    db.delete_episode_rows(target['slug'], [target['episodeId']], _NoopStorage())
    assert db.get_listening_progress(target['slug'], target['episodeId'], profile_id=1) is None
    pulled = sync(db, device='device-b', since=0)['progress']
    assert [(e['slug'], e['episodeId'], e['deleted']) for e in pulled] == [(target['slug'], target['episodeId'], True)]
    assert db.get_listening_up_next(profile_id=1)['items'] == []
    after_state = db.listening_up_next_state(db.get_connection(), profile_id=1)
    assert after_state['changedAt'] > before_state['changedAt']


def test_up_next_edits_apply_in_order_and_skip_absent_episodes():
    from database.listening import apply_up_next_edits
    a, b, c = (1, 'a'), (1, 'b'), (1, 'c')

    def edit(action, episode=None, place=None, after=None):
        return {'action': action, 'episode': episode, 'place': place, 'after': after}

    assert apply_up_next_edits([a], [edit('add', b, 'next'), edit('add', c, 'after', after=a)]) == [b, a, c]
    assert apply_up_next_edits([a, b], [edit('move', c, 'next'), edit('remove', c), edit('add', b, 'after', after=c)]) == [a, b]
    assert apply_up_next_edits([a, b], [edit('move', a, 'after', after=a)]) == [a, b]
    assert apply_up_next_edits([a, b], [edit('clear')]) == []


def test_validate_up_next_takes_items_or_edits_not_both():
    assert listening_sync.validate_up_next({'changedAt': 1, 'items': []}) == {'changedAt': 1, 'items': []}
    assert listening_sync.validate_up_next({'edits': []}) == {'edits': []}
    with pytest.raises(ValueError):
        listening_sync.validate_up_next({'changedAt': 1, 'items': [], 'edits': []})
    with pytest.raises(ValueError):
        listening_sync.validate_up_next({'changedAt': 1})


SESSION_ID = '0b7c1a52-3f0e-4d6e-9c1a-5a8e2f4d7b10'


def raw_session(**extra):
    return {'sessionId': SESSION_ID, 'slug': 'example-podcast', 'episodeId': 'a1b2c3d4e5f0', 'startedAt': NOW,
            'utcOffsetMinutes': 60, 'wallSeconds': 60, 'fromPositionSeconds': 0, 'toPositionSeconds': 90,
            'endReason': 'paused', **extra}


def sessions_request(*entries, **block):
    return {'deviceId': 'd', 'clientTime': NOW, 'sessions': {'sessions': list(entries), **block}}


def test_a_session_is_normalised_with_defaults():
    got = validate_request(sessions_request(raw_session(sessionId=SESSION_ID.upper())))['sessions']
    assert got['cursor'] == 0
    entry = got['sessions'][0]
    assert entry['sessionId'] == SESSION_ID and entry['skippedSeconds'] == 0.0 and entry['speed'] == 1.0
    assert entry['trimSavedSeconds'] == 0.0 and entry['audio'] == 'clean' and entry['showKey'] is None
    assert entry['mediaVersion'] is None and entry['originalFromPositionSeconds'] is None


def test_no_sessions_block_is_none():
    assert validate_request({'deviceId': 'd', 'clientTime': NOW})['sessions'] is None


@pytest.mark.parametrize('field,value', [
    ('sessionId', 'not-a-uuid'), ('sessionId', 5), ('slug', ''), ('showKey', 'nope'), ('episodeId', None),
    ('mediaVersion', -1), ('audio', 'other'), ('startedAt', -1), ('startedAt', 4_102_444_800_001),
    ('startedAt', 1.5), ('utcOffsetMinutes', 841), ('utcOffsetMinutes', -841), ('wallSeconds', -1),
    ('wallSeconds', 86_401), ('wallSeconds', '5'), ('fromPositionSeconds', -1),
    ('toPositionSeconds', 10_000_001), ('originalFromPositionSeconds', -1), ('speed', 0), ('speed', 16.5),
    ('trimSavedSeconds', -1), ('skippedSeconds', -1), ('skippedSeconds', True), ('endReason', 'stopped'),
    ('endReason', None),
])
def test_a_bad_session_field_names_its_index(field, value):
    with pytest.raises(ValueError, match=rf'sessions: sessions\[1\]: .*{field}'):
        validate_request(sessions_request(raw_session(), raw_session(**{field: value})))


def test_a_session_missing_a_required_field_is_rejected():
    entry = raw_session()
    del entry['endReason']
    with pytest.raises(ValueError, match=r'sessions\[0\]: endReason'):
        validate_request(sessions_request(entry))


def test_501_sessions_are_rejected_and_500_accepted():
    with pytest.raises(ValueError):
        validate_request(sessions_request(*[raw_session()] * 501))
    assert validate_request(sessions_request(*[raw_session()] * 500))


def test_a_sessions_block_must_be_an_object_with_a_valid_cursor():
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'sessions': []})
    with pytest.raises(ValueError):
        validate_request(sessions_request(cursor=-1))
