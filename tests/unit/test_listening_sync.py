"""Listening progress tables and the sync merge: migration, cascade, ordering, clocks, paging, rollback."""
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


def sync(db, device='device-a', progress=(), since=0, client_time=NOW, up_next=None, now=NOW):
    body = {'deviceId': device, 'clientTime': client_time, 'since': since, 'progress': list(progress)}
    if up_next is not None:
        body['upNext'] = up_next
    return listening_sync.sync(db, validate_request(body), now)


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
    assert db.listening_up_next_state(conn)['seq'] not in seqs


def test_newest_change_wins_in_both_orders(db):
    sync(db, 'device-a', [item(0, 10.0, NOW - 5000)])
    sync(db, 'device-b', [item(0, 99.0, NOW - 1000)])
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0')['positionSeconds'] == 99.0
    sync(db, 'device-c', [item(0, 5.0, NOW - 9000)])
    stored = db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0')
    assert stored['positionSeconds'] == 99.0 and stored['deviceId'] == 'device-b'


def test_equal_timestamps_resolve_to_the_higher_device_id_in_either_order(db):
    sync(db, 'device-a', [item(0, 1.0, NOW)])
    sync(db, 'device-b', [item(0, 2.0, NOW)])
    sync(db, 'device-a', [item(0, 3.0, NOW)])
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0')['positionSeconds'] == 2.0


def test_a_fast_clock_is_corrected(db):
    sync(db, 'fast', [item(0, 50.0, NOW + 10 * MINUTE - MINUTE)], client_time=NOW + 10 * MINUTE)
    stored = db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0')
    assert stored['changedAt'] == NOW - MINUTE


def test_a_slow_clock_is_corrected_so_a_later_real_change_wins(db):
    sync(db, 'fast', [item(0, 50.0, NOW + 10 * MINUTE - 2 * MINUTE)], client_time=NOW + 10 * MINUTE)
    sync(db, 'slow', [item(0, 80.0, NOW - 10 * MINUTE - MINUTE)], client_time=NOW - 10 * MINUTE)
    stored = db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0')
    assert stored['positionSeconds'] == 80.0 and stored['changedAt'] == NOW - MINUTE


def test_a_corrected_time_in_the_future_is_clamped_to_server_time(db):
    sync(db, 'device-a', [item(0, 5.0, NOW + 5 * MINUTE)])
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0')['changedAt'] == NOW


def test_a_tombstone_reaches_other_devices(db):
    first = sync(db, 'device-a', [item(0)])
    sync(db, 'device-b', [{**ep(0), 'changedAt': NOW + 1, 'deleted': True}], since=first['cursor'], client_time=NOW + 1,
         now=NOW + 1)
    result = sync(db, 'device-a', since=first['cursor'], now=NOW + 2, client_time=NOW + 2)
    assert [(e['episodeId'], e['deleted']) for e in result['progress']] == [('a1b2c3d4e5f0', True)]
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0') is None


def test_unknown_feed_and_episode_are_skipped_not_rejected(db):
    result = sync(db, 'device-a', [{**item(0), 'slug': 'missing'}, {**item(0), 'episodeId': 'nope'}, item(1)])
    assert [s['reason'] for s in result['skipped']] == ['unknown feed', 'unknown episode']
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f1')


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
    listing = db.get_listening_up_next()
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
    before = db.listening_up_next_state(db.get_connection())['seq']
    db.delete_podcast('example-podcast')
    conn = db.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM listening_progress').fetchone()[0] == 1
    assert [i['slug'] for i in db.get_listening_up_next()['items']] == ['other-podcast']
    assert db.listening_up_next_state(conn)['seq'] > before


def test_clear_for_a_slug_writes_tombstones_and_keeps_up_next(db):
    first = sync(db, 'device-a', [item(0), item(1)], up_next={'changedAt': NOW, 'items': [ep(0)]})
    assert db.listening_clear(NOW + 10, 'example-podcast') == 2
    assert [i['episodeId'] for i in db.get_listening_up_next()['items']] == ['a1b2c3d4e5f0']
    result = sync(db, 'device-a', since=first['cursor'], now=NOW + 20, client_time=NOW + 20)
    assert [e['deleted'] for e in result['progress']] == [True, True]


def test_clear_everything_empties_up_next_and_tells_devices(db):
    first = sync(db, 'device-a', [item(0)], up_next={'changedAt': NOW, 'items': [ep(0)]})
    db.listening_clear(NOW + 10)
    assert db.get_listening_up_next()['items'] == []
    result = sync(db, 'device-b', since=first['cursor'] - 1, now=NOW + 20, client_time=NOW + 20)
    assert result['upNext']['items'] == []


def test_a_deleted_entry_stays_deleted_when_an_older_change_arrives_much_later(db):
    sync(db, 'device-a', [item(0, at=NOW)])
    db.listening_clear(NOW + 10, 'example-podcast')
    later = NOW + 5 * 365 * 24 * 3600 * 1000
    sync(db, 'device-b', [item(0, 99.0, at=NOW + 5)], now=later, client_time=later)
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0') is None
    assert db.get_connection().execute('SELECT deleted FROM listening_progress').fetchone()[0] == 1


def test_a_deleted_feed_leaves_no_tombstones_and_later_pushes_are_skipped(db):
    sync(db, 'device-a', [item(0)])
    db.delete_podcast('example-podcast')
    result = sync(db, 'device-b', [item(0)])
    assert [s['reason'] for s in result['skipped']] == ['unknown feed']
    assert db.get_connection().execute('SELECT COUNT(*) FROM listening_progress').fetchone()[0] == 0


def test_an_up_next_list_with_nothing_resolvable_keeps_the_stored_list(db):
    sync(db, 'device-a', up_next={'changedAt': NOW, 'items': [ep(0), ep(1)]})
    seq = db.listening_up_next_state(db.get_connection())['seq']
    gone = {'slug': 'missing', 'episodeId': 'nope'}
    result = sync(db, 'device-b', up_next={'changedAt': NOW + 5, 'items': [gone]}, now=NOW + 5, client_time=NOW + 5)
    assert [s['reason'] for s in result['skipped']] == ['unknown feed']
    assert [i['episodeId'] for i in db.get_listening_up_next()['items']] == ['a1b2c3d4e5f0', 'a1b2c3d4e5f1']
    assert db.listening_up_next_state(db.get_connection())['seq'] == seq


def test_an_empty_up_next_list_still_clears(db):
    sync(db, 'device-a', up_next={'changedAt': NOW, 'items': [ep(0)]})
    sync(db, 'device-b', up_next={'changedAt': NOW + 5, 'items': []}, now=NOW + 5, client_time=NOW + 5)
    assert db.get_listening_up_next()['items'] == []


def test_a_partly_resolved_up_next_list_stores_the_resolved_items_in_order(db):
    gone = {'slug': 'missing', 'episodeId': 'nope'}
    result = sync(db, 'device-a', up_next={'changedAt': NOW, 'items': [ep(2), gone, ep(0)]})
    assert len(result['skipped']) == 1
    assert [i['episodeId'] for i in db.get_listening_up_next()['items']] == ['a1b2c3d4e5f2', 'a1b2c3d4e5f0']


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
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0')['positionSeconds'] == 20.0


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
    quiet = listening_sync.sync(db, validate_request(body), NOW)
    assert set(quiet) == {'cursor', 'serverTime', 'skipped'}
    assert quiet['cursor'] == 1 and [s['reason'] for s in quiet['skipped']] == ['unknown feed']
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0')['positionSeconds'] == 44.0
    assert [e['episodeId'] for e in sync(db, 'device-c')['progress']] == ['a1b2c3d4e5f1', 'a1b2c3d4e5f0']


def test_pull_must_be_a_boolean():
    with pytest.raises(ValueError):
        validate_request({'deviceId': 'd', 'clientTime': NOW, 'pull': 'no'})


def test_the_clear_wins_over_a_change_stored_later_than_its_clock(db):
    sync(db, 'zzz-device', [item(0, 5.0, NOW + 5000)], now=NOW + 5000, client_time=NOW + 5000)
    assert db.listening_clear(NOW, 'example-podcast') == 1
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0') is None


def test_the_same_episode_twice_in_one_request_keeps_the_newer_with_one_seq(db):
    sync(db, 'device-a', [item(0, 1.0, NOW - 5), item(0, 2.0, NOW), item(0, 3.0, NOW - 9)])
    assert db.get_listening_progress('example-podcast', 'a1b2c3d4e5f0')['positionSeconds'] == 2.0
    assert db.listening_seq(db.get_connection()) == 1
