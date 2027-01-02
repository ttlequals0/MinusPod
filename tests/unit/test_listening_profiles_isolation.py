"""Two profiles on one server keep separate listening data."""
from unittest.mock import MagicMock

import pytest

import listening_sync
from database import Database
from listening_sync import validate_request

NOW = 1_800_000_000_000
SLUG = 'example-podcast'
EP = 'a1b2c3d4e5f0'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.create_podcast(SLUG, 'https://example.com/a.xml', 'Example Podcast')
    for number in range(3):
        instance.upsert_episode(SLUG, f'a1b2c3d4e5f{number}', title=f'Episode {number}')
    instance.profile_two = instance.create_profile('second-user', 'Second')['id']
    instance.profile_one = instance.first_profile_id()
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def sync(db, profile_id, device, *, progress=(), up_next=None, statistics=None, items=None, since=0):
    body = {'deviceId': device, 'clientTime': NOW, 'since': since, 'progress': list(progress)}
    for key, value in (('upNext', up_next), ('statistics', statistics), ('items', items)):
        if value is not None:
            body[key] = value
    return listening_sync.sync(db, validate_request(body), NOW, profile_id=profile_id)


def progress(position, episode=EP, at=NOW):
    return {'slug': SLUG, 'episodeId': episode, 'positionSeconds': position, 'played': False, 'changedAt': at}


def item(ident, value=1):
    return {'kind': 'queue', 'id': ident, 'value': value, 'changedAt': NOW}


def count(db, table, profile_id):
    return db.get_connection().execute(f'SELECT COUNT(*) FROM {table} WHERE profile_id = ?', (profile_id,)).fetchone()[0]  # noqa: S608


def fill(db, profile_id, position):
    device = f'device-{profile_id}'
    sync(db, profile_id, device, progress=[progress(position)],
         up_next={'changedAt': NOW, 'items': [{'slug': SLUG, 'episodeId': 'a1b2c3d4e5f1'}]},
         statistics={'cursor': 0, 'days': [{'deviceId': device, 'day': '2026-12-30', 'slug': SLUG, 'listened': int(position)}]},
         items={'cursor': 0, 'items': [item('shared', int(position))]})


def test_each_profile_reads_only_its_own_data(db):
    fill(db, db.profile_one, 10.0)
    fill(db, db.profile_two, 99.0)
    assert db.get_listening_progress(SLUG, EP, profile_id=db.profile_one)['positionSeconds'] == 10.0
    assert db.get_listening_progress(SLUG, EP, profile_id=db.profile_two)['positionSeconds'] == 99.0
    other = sync(db, db.profile_two, 'device-new', statistics={'cursor': 0, 'days': []}, items={'cursor': 0, 'items': []})
    assert [e['positionSeconds'] for e in other['progress']] == [99.0]
    assert [d['listened'] for d in other['statistics']['days']] == [99]
    assert [i['value'] for i in other['items']['items']] == [99]
    assert other['upNext']['items'][0]['episodeId'] == 'a1b2c3d4e5f1'
    assert db.get_listening_up_next(profile_id=db.profile_one)['items'][0]['episodeId'] == 'a1b2c3d4e5f1'


def test_totals_and_library_ids_are_separate(db):
    fill(db, db.profile_one, 10.0)
    sync(db, db.profile_two, 'device-2', items={'cursor': 0, 'items': [item('a', 'xy'), item('b', None)]})
    conn = db.get_connection()
    assert db.listening_item_totals(conn, profile_id=db.profile_one) == (1, 2, 1)
    assert db.listening_item_totals(conn, profile_id=db.profile_two) == (1, 4, 2)
    assert db.listening_statistics_count(conn, profile_id=db.profile_one) == 1
    assert db.listening_statistics_count(conn, profile_id=db.profile_two) == 0
    assert db.listening_library_id(conn, db.profile_one) != db.listening_library_id(conn, db.profile_two)


def test_clearing_one_profile_leaves_the_other(db):
    fill(db, db.profile_one, 10.0)
    fill(db, db.profile_two, 99.0)
    one_library = db.listening_library_id(db.get_connection(), db.profile_one)
    assert db.listening_clear(NOW + 5, profile_id=db.profile_one) == 1
    assert db.get_listening_progress(SLUG, EP, profile_id=db.profile_one) is None
    assert db.get_listening_up_next(profile_id=db.profile_one)['items'] == []
    assert count(db, 'listening_items', db.profile_one) == 0 and count(db, 'listening_statistics', db.profile_one) == 0
    assert db.listening_library_id(db.get_connection(), db.profile_one) != one_library
    assert db.get_listening_progress(SLUG, EP, profile_id=db.profile_two)['positionSeconds'] == 99.0
    assert len(db.get_listening_up_next(profile_id=db.profile_two)['items']) == 1
    assert count(db, 'listening_items', db.profile_two) == 1 and count(db, 'listening_statistics', db.profile_two) == 1
    assert db.listening_item_totals(db.get_connection(), profile_id=db.profile_two) == (1, 2, 1)


def test_deleting_a_profile_removes_only_its_rows(db):
    fill(db, db.profile_one, 10.0)
    fill(db, db.profile_two, 99.0)
    assert db.delete_profile(db.profile_two) is True
    conn = db.get_connection()
    for table in ('listening_progress', 'listening_up_next', 'listening_up_next_state', 'listening_statistics',
                  'listening_items', 'listening_totals'):
        assert count(db, table, db.profile_two) == 0, table
        assert count(db, table, db.profile_one) == 1, table
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_deleting_an_episode_tombstones_progress_and_trims_up_next_for_every_profile(db):
    fill(db, db.profile_one, 10.0)
    fill(db, db.profile_two, 99.0)
    conn = db.get_connection()
    before = {p: db.listening_up_next_state(conn, profile_id=p)['seq'] for p in (db.profile_one, db.profile_two)}
    db.delete_episode_rows(SLUG, [EP, 'a1b2c3d4e5f1'], MagicMock())
    for profile in (db.profile_one, db.profile_two):
        assert db.get_listening_progress(SLUG, EP, profile_id=profile) is None
        assert conn.execute('SELECT deleted FROM listening_progress WHERE profile_id = ? AND episode_id = ?',
                            (profile, EP)).fetchone()[0] == 1
        assert db.get_listening_up_next(profile_id=profile)['items'] == []
        assert db.listening_up_next_state(conn, profile_id=profile)['seq'] > before[profile]


def test_deleting_a_podcast_removes_rows_for_every_profile(db):
    fill(db, db.profile_one, 10.0)
    fill(db, db.profile_two, 99.0)
    assert db.delete_podcast(SLUG)
    conn = db.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM listening_progress').fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM listening_up_next').fetchone()[0] == 0
    for profile in (db.profile_one, db.profile_two):
        assert db.listening_up_next_state(conn, profile_id=profile)['seq'] > 0


def test_a_profile_at_its_item_limit_is_rejected_while_the_other_still_syncs(db):
    db.set_setting('client_items_per_profile', '2')
    sync(db, db.profile_one, 'device-1', items={'cursor': 0, 'items': [item('a'), item('b')]})
    with pytest.raises(listening_sync.QuotaError):
        sync(db, db.profile_one, 'device-1', items={'cursor': 0, 'items': [item('c')]})
    sync(db, db.profile_two, 'device-2', items={'cursor': 0, 'items': [item('a'), item('b')]})
    assert count(db, 'listening_items', db.profile_one) == count(db, 'listening_items', db.profile_two) == 2


def test_statistics_limits_apply_per_profile(db):
    db.set_setting('client_statistics_rows_per_profile', '1')

    def day(profile):
        return {'cursor': 0, 'days': [{'deviceId': 'd', 'day': '2026-12-30', 'slug': SLUG, 'listened': profile}]}

    sync(db, db.profile_one, 'd', statistics=day(1))
    sync(db, db.profile_two, 'd', statistics=day(2))
    reply = sync(db, db.profile_one, 'd', statistics={'cursor': 0, 'days': [
        {'deviceId': 'd', 'day': '2026-12-31', 'slug': SLUG, 'listened': 1}]})
    assert reply['statisticsRejected'] == {'days': [0]}


def test_every_method_needs_an_explicit_profile(db):
    with pytest.raises(TypeError):
        db.get_listening_up_next()
    with pytest.raises(TypeError):
        db.listening_clear(NOW)
    with pytest.raises(TypeError):
        listening_sync.sync(db, validate_request({'deviceId': 'd', 'clientTime': NOW}), NOW)
