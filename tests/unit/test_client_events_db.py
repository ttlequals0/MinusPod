"""The change feed table on an existing database, and the retention that protects episodes in use."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from database import Database
from tests.client_helpers import profile_by_username
from utils.time import now_ms

SLUG = 'use-show'
DAY_MS = 86_400_000


@pytest.fixture
def db(tmp_path):
    Database._instance = None
    instance = Database(data_dir=str(tmp_path))
    instance.set_setting('retention_days', '30', is_default=False)
    yield instance
    Database._instance = None


def days_ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime('%Y-%m-%dT%H:%M:%SZ')


def seed(db, episode_id, *, age=40, status='processed'):
    if not db.get_podcast_row(SLUG):
        db.create_podcast(SLUG, 'https://example.com/use.xml', 'Use Show')
    db.upsert_episode(SLUG, episode_id, original_url=f'https://example.com/{episode_id}.mp3', title=episode_id,
                      status=status)
    conn = db.get_connection()
    conn.execute("UPDATE episodes SET processed_file = ?, processed_at = ? WHERE episode_id = ?",
                 (f'{episode_id}.mp3', days_ago(age), episode_id))
    conn.commit()


def podcast_id(db):
    return db.get_podcast_row(SLUG)['id']


def up_next(db, profile_id, episode_id):
    conn = db.get_connection()
    at = now_ms()
    conn.execute("INSERT INTO listening_up_next (profile_id, position, podcast_id, episode_id) "
                 "VALUES (?, (SELECT COUNT(*) FROM listening_up_next WHERE profile_id = ?), ?, ?)",
                 (profile_id, profile_id, podcast_id(db), episode_id))
    conn.commit()
    return at


def progress(db, profile_id, episode_id, *, position=30.0, played=0, deleted=0, age_days=1):
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO listening_progress (profile_id, podcast_id, episode_id, position_seconds, played, changed_at, "
        "device_id, seq, deleted) VALUES (?, ?, ?, ?, ?, ?, 'phone', 1, ?)",
        (profile_id, podcast_id(db), episode_id, position, played, now_ms() - age_days * DAY_MS, deleted))
    conn.commit()


def swept(db):
    """Episode ids the processed sweep resets."""
    storage = MagicMock()
    storage.cleanup_episode_files.return_value = 0
    storage.delete_original_only.return_value = (True, 0)
    before = {r['episode_id'] for r in db.get_connection().execute("SELECT episode_id FROM episodes WHERE status != 'discovered'")}
    db.cleanup_old_episodes(storage=storage)
    after = {r['episode_id'] for r in db.get_connection().execute("SELECT episode_id FROM episodes WHERE status != 'discovered'")}
    return before - after


def test_an_existing_database_gets_the_events_table_and_keeps_its_data(tmp_path):
    Database._instance = None
    first = Database(data_dir=str(tmp_path))
    first.create_podcast(SLUG, 'https://example.com/use.xml', 'Use Show')
    conn = first.get_connection()
    conn.execute("DROP TABLE client_events")
    conn.commit()
    Database._instance = None
    upgraded = Database(data_dir=str(tmp_path))
    assert upgraded.get_connection().execute("SELECT COUNT(*) FROM client_events").fetchone()[0] == 0
    assert upgraded.record_client_event('wrap_ready', year=2026)
    assert upgraded.get_podcast_row(SLUG) and profile_by_username(upgraded, 'owner')
    Database._instance = None


def test_an_existing_database_gets_the_announced_ready_column_and_keeps_its_events(tmp_path):
    Database._instance = None
    first = Database(data_dir=str(tmp_path))
    first.create_podcast(SLUG, 'https://example.com/use.xml', 'Use Show')
    first.record_client_event('wrap_ready', year=2026)
    conn = first.get_connection()
    conn.execute("ALTER TABLE client_events DROP COLUMN announced_ready")
    conn.commit()
    Database._instance = None
    upgraded = Database(data_dir=str(tmp_path))
    rows = upgraded.get_connection().execute("SELECT type, announced_ready FROM client_events").fetchall()
    assert [(r['type'], r['announced_ready']) for r in rows] == [('wrap_ready', None)]
    Database._instance = None


class TestRetentionInUse:
    def test_an_unused_old_episode_is_swept(self, db):
        seed(db, 'old-unused')
        assert swept(db) == {'old-unused'}

    def test_up_next_protects_without_a_window(self, db):
        seed(db, 'queued-up', age=400)
        up_next(db, db.first_profile_id(), 'queued-up')
        assert swept(db) == set()

    def test_partly_played_protects_within_the_window_and_not_after_it(self, db):
        seed(db, 'recent')
        seed(db, 'stale')
        progress(db, db.first_profile_id(), 'recent', age_days=5)
        progress(db, db.first_profile_id(), 'stale', age_days=45)
        assert swept(db) == {'stale'}

    def test_the_window_is_the_setting(self, db):
        db.set_setting('client_retention_protect_days', '60', is_default=False)
        seed(db, 'stale')
        progress(db, db.first_profile_id(), 'stale', age_days=45)
        assert swept(db) == set()

    @pytest.mark.parametrize('kwargs', [{'played': 1}, {'deleted': 1}, {'position': 0}])
    def test_played_tombstoned_or_unstarted_progress_does_not_protect(self, db, kwargs):
        seed(db, 'done')
        progress(db, db.first_profile_id(), 'done', **kwargs)
        assert swept(db) == {'done'}

    def test_another_profile_using_the_episode_protects_it(self, db):
        other = db.create_profile('other-user', 'Other')['id']
        seed(db, 'theirs')
        progress(db, other, 'theirs')
        assert swept(db) == set()

    def test_disabled_protection_sweeps_everything_as_before(self, db):
        db.set_setting('client_retention_protect_in_use', 'false', is_default=False)
        seed(db, 'queued-up')
        seed(db, 'partly')
        up_next(db, db.first_profile_id(), 'queued-up')
        progress(db, db.first_profile_id(), 'partly')
        assert swept(db) == {'queued-up', 'partly'}

    def test_a_requested_episode_still_in_the_queue_is_kept(self, db):
        seed(db, 'asked')
        seed(db, 'asked-done')
        pid = podcast_id(db)
        db.record_client_requests(db.first_profile_id(), None, [(pid, 'asked'), (pid, 'asked-done')], 'prepare')
        db.get_connection().execute(
            "INSERT INTO auto_process_queue (podcast_id, episode_id, original_url, status) VALUES (?, 'asked', 'u', 'pending')", (pid,))
        db.get_connection().commit()
        assert swept(db) == {'asked-done'}

    def test_the_originals_sweep_is_not_protected(self, db):
        db.set_setting('original_retention_days', '7', is_default=False)
        seed(db, 'kept-cut', age=10)
        db.get_connection().execute("UPDATE episodes SET original_file = 'kept-cut-original.mp3' WHERE episode_id = 'kept-cut'")
        db.get_connection().commit()
        up_next(db, db.first_profile_id(), 'kept-cut')
        storage = MagicMock()
        storage.delete_original_only.return_value = (True, 0)
        db.cleanup_old_episodes(storage=storage)
        storage.delete_original_only.assert_called_once()

    def test_the_other_keep_rules_still_apply_with_protection_on(self, db):
        db.set_setting('unfetched_retention_days', '90', is_default=False)
        seed(db, 'unfetched-40', age=40)
        seed(db, 'fetched-old', age=100)
        assert swept(db) == {'fetched-old'}
