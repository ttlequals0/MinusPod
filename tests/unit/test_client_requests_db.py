"""The request ledger: the server-local day, the reset, who requested what, retention and migration."""
from datetime import datetime, timedelta, timezone

import pytest

from database import Database
from database.client_requests import local_day, next_reset
from database.settings import instance_zone
from tests.client_helpers import issue_device
from utils.time import utc_now_iso


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    d = Database(data_dir=str(tmp_path))
    d.create_podcast('ledger-example', 'https://example.com/ledger.xml', 'Ledger')
    for ident in ('aaaaaaaaaaa1', 'aaaaaaaaaaa2'):
        d.upsert_episode('ledger-example', ident, title=ident, original_url=f'https://example.com/{ident}.mp3')
    yield d
    Database._instance = None  # type: ignore[attr-defined]


def zone(db, name):
    db.set_setting('notification_timezone', name, is_default=False)


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


def test_the_zone_is_the_schedule_zone_and_utc_without_one(db):
    assert instance_zone(db) is timezone.utc
    zone(db, 'Asia/Tokyo')
    assert str(instance_zone(db)) == 'Asia/Tokyo'


@pytest.mark.parametrize('name,now,day,reset', [
    ('UTC', utc(2027, 3, 1, 23, 59), '2027-03-01', utc(2027, 3, 2)),
    ('Asia/Tokyo', utc(2027, 3, 1, 14, 59), '2027-03-01', utc(2027, 3, 1, 15)),
    ('Asia/Tokyo', utc(2027, 3, 1, 15, 0), '2027-03-02', utc(2027, 3, 2, 15)),
    ('America/Los_Angeles', utc(2027, 3, 1, 7, 59), '2027-02-28', utc(2027, 3, 1, 8)),
    ('America/Los_Angeles', utc(2027, 3, 1, 8, 0), '2027-03-01', utc(2027, 3, 2, 8)),
    # 23-hour day: clocks go forward on 2027-03-14 in Los Angeles.
    ('America/Los_Angeles', utc(2027, 3, 14, 10, 0), '2027-03-14', utc(2027, 3, 15, 7)),
    # 25-hour day: clocks go back on 2027-11-07.
    ('America/Los_Angeles', utc(2027, 11, 7, 10, 0), '2027-11-07', utc(2027, 11, 8, 8)),
])
def test_the_day_and_the_reset_follow_local_midnight(db, name, now, day, reset):
    zone(db, name)
    assert local_day(instance_zone(db), now) == day
    assert next_reset(instance_zone(db), now) == reset


def test_a_request_is_counted_on_its_local_day(db):
    profile = db.first_profile_id()
    zone(db, 'Asia/Tokyo')
    pid = db.get_podcast_row('ledger-example')['id']
    db.record_client_requests(profile, None, [(pid, 'aaaaaaaaaaa1')], 'prepare')
    row = db.get_connection().execute("SELECT day, requested_at FROM client_processing_requests").fetchone()
    assert row['day'] == local_day(instance_zone(db)) and db.requests_used_today(profile) == 1
    db.get_connection().execute("UPDATE client_processing_requests SET day = '2000-01-01'")
    db.get_connection().commit()
    assert db.requests_used_today(profile) == 0


def test_the_day_follows_a_zone_change(db):
    profile = db.first_profile_id()
    pid = db.get_podcast_row('ledger-example')['id']
    db.record_client_requests(profile, None, [(pid, 'aaaaaaaaaaa1')], 'prepare')
    zone(db, 'Pacific/Kiritimati')  # a day ahead of UTC for most of the day
    expected = 1 if local_day(instance_zone(db)) == utc_now_iso()[:10] else 0
    assert db.requests_used_today(profile) == expected


def test_reset_hides_earlier_rows_and_keeps_them(db):
    profile = db.first_profile_id()
    pid = db.get_podcast_row('ledger-example')['id']
    db.record_client_requests(profile, None, [(pid, 'aaaaaaaaaaa1')], 'prepare')
    assert db.reset_profile_requests(profile) is True
    assert db.requests_used_today(profile) == 0
    db.record_client_requests(profile, None, [(pid, 'aaaaaaaaaaa2')], 'prepare')
    assert db.requests_used_today(profile) == 1
    assert len(db.get_connection().execute("SELECT 1 FROM client_processing_requests").fetchall()) == 2
    assert db.reset_profile_requests(9999) is False


def test_limit_rejects_a_batch_that_does_not_fit(db):
    profile, pid = db.first_profile_id(), db.get_podcast_row('ledger-example')['id']
    keys = [(pid, 'aaaaaaaaaaa1'), (pid, 'aaaaaaaaaaa2')]
    assert db.record_client_requests(profile, None, keys, 'prepare', limit=1) is None
    assert db.requests_used_today(profile) == 0
    assert len(db.record_client_requests(profile, None, keys, 'prepare', limit=2)) == 2


def test_requesting_profiles_end_when_the_episode_is_finalized(db):
    first = db.first_profile_id()
    second = db.create_profile('listener2', 'Two')['id']
    pid = db.get_podcast_row('ledger-example')['id']
    db.record_client_requests(first, None, [(pid, 'aaaaaaaaaaa1')], 'prepare')
    db.record_client_requests(second, None, [(pid, 'aaaaaaaaaaa1')], 'audio')
    assert db.profiles_requesting_episode(pid, 'aaaaaaaaaaa1') == [first, second]
    assert db.open_requests_of_profile(first, [(pid, 'aaaaaaaaaaa1'), (pid, 'aaaaaaaaaaa2')]) == {(pid, 'aaaaaaaaaaa1')}
    future = (datetime.now(timezone.utc) + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
    db.get_connection().execute("UPDATE episodes SET processed_at = ? WHERE episode_id = 'aaaaaaaaaaa1'", (future,))
    db.get_connection().commit()
    assert db.profiles_requesting_episode(pid, 'aaaaaaaaaaa1') == []
    assert db.open_requests_of_profile(first, [(pid, 'aaaaaaaaaaa1')]) == set()


def test_purge_removes_only_rows_past_the_retention(db):
    profile, pid = db.first_profile_id(), db.get_podcast_row('ledger-example')['id']
    db.record_client_requests(profile, None, [(pid, 'aaaaaaaaaaa1'), (pid, 'aaaaaaaaaaa2')], 'prepare')
    db.get_connection().execute(
        "UPDATE client_processing_requests SET requested_at = '2000-01-01T00:00:00.000000Z' WHERE episode_id = 'aaaaaaaaaaa1'")
    db.get_connection().commit()
    assert db.purge_client_requests(30) == 1
    assert [r['episode_id'] for r in db.get_connection().execute("SELECT episode_id FROM client_processing_requests")] == ['aaaaaaaaaaa2']


def test_deleting_a_profile_or_feed_removes_its_rows_and_a_removed_device_keeps_them(db):
    owner = db.first_profile_id()
    other = db.create_profile('listener2', 'Two')['id']
    device = issue_device(db, other, 'phone')
    pid = db.get_podcast_row('ledger-example')['id']
    db.record_client_requests(other, device['id'], [(pid, 'aaaaaaaaaaa1')], 'prepare')
    db.revoke_device(other, 'phone')
    db.get_connection().execute("DELETE FROM device_tokens")
    db.get_connection().commit()
    row = db.get_connection().execute("SELECT device_id FROM client_processing_requests").fetchone()
    assert row['device_id'] is None
    db.delete_profile(other)
    assert db.get_connection().execute("SELECT COUNT(*) FROM client_processing_requests").fetchone()[0] == 0
    db.record_client_requests(owner, None, [(pid, 'aaaaaaaaaaa1')], 'prepare')
    db.delete_podcast('ledger-example')
    assert db.get_connection().execute("SELECT COUNT(*) FROM client_processing_requests").fetchone()[0] == 0


def test_migration_adds_the_table_and_column_and_keeps_rows(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    first = Database(data_dir=str(tmp_path))
    first.create_profile('listener2', 'Two')
    conn = first.get_connection()
    conn.execute("DROP TABLE client_processing_requests")
    conn.execute("ALTER TABLE profiles DROP COLUMN requests_reset_at")
    conn.commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    assert sorted(p['username'] for p in upgraded.list_profiles()) == ['listener2', 'owner']
    assert upgraded.requests_used_today(upgraded.first_profile_id()) == 0
    assert upgraded.reset_profile_requests(upgraded.first_profile_id()) is True
    Database._instance = None  # type: ignore[attr-defined]
