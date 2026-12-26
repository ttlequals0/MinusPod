"""Old deletion marks are cleared once on upgrade so the auto-finish sweep deletes nothing."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

GATE = 'clear_stale_episode_deletion_marks_once'


def _mark(db, slug, episode_id, removes_row=True):
    db.upsert_episode(slug, episode_id, title='Ep', status='processed')
    db.mark_episodes_for_deletion(slug, [episode_id], removes_row=removes_row)
    assert db.get_episode(slug, episode_id)['deletion_requested_at']


def _intent(db, slug, episode_id):
    row = db.get_connection().execute(
        "SELECT e.deletion_removes_row FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "
        "WHERE p.slug = ? AND e.episode_id = ?", (slug, episode_id)).fetchone()
    return row[0]


def test_marks_are_cleared_once_and_rows_kept(temp_db):
    temp_db.create_podcast('example-local', 'local://example-local', 'Local', feed_type='local')
    temp_db.create_podcast('one-offs', 'youtube://one-offs', 'One-offs', feed_type='youtube')
    temp_db.update_podcast('one-offs', youtube_source_kind='oneoff')
    _mark(temp_db, 'example-local', 'a1b2c3d4e5f6')
    _mark(temp_db, 'one-offs', 'b1c2d3e4f5a6')
    conn = temp_db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.commit()

    temp_db._run_schema_migrations()

    for slug, episode_id in (('example-local', 'a1b2c3d4e5f6'), ('one-offs', 'b1c2d3e4f5a6')):
        episode = temp_db.get_episode(slug, episode_id)
        assert episode is not None
        assert episode['deletion_requested_at'] is None
        assert _intent(temp_db, slug, episode_id) is None
    assert temp_db.list_deletion_ready_episodes() == []

    _mark(temp_db, 'example-local', 'c1d2e3f4a5b6')
    temp_db._run_schema_migrations()
    assert temp_db.get_episode('example-local', 'c1d2e3f4a5b6')['deletion_requested_at']


def test_existing_database_gains_the_intent_column_with_rows_kept(temp_db):
    temp_db.create_podcast('example-local', 'local://example-local', 'Local', feed_type='local')
    temp_db.upsert_episode('example-local', 'a1b2c3d4e5f6', title='Ep', status='processed')
    conn = temp_db.get_connection()
    conn.execute("ALTER TABLE episodes DROP COLUMN deletion_removes_row")
    conn.commit()

    temp_db._run_schema_migrations()

    assert temp_db.get_episode('example-local', 'a1b2c3d4e5f6') is not None
    assert _intent(temp_db, 'example-local', 'a1b2c3d4e5f6') is None


def test_soft_mark_neither_deletes_nor_downgrades_a_hard_mark(temp_db):
    temp_db.create_podcast('example-local', 'local://example-local', 'Local', feed_type='local')
    _mark(temp_db, 'example-local', 'a1b2c3d4e5f6', removes_row=False)
    assert temp_db.list_deletion_ready_episodes() == []
    assert not temp_db.is_deletion_ready('example-local', 'a1b2c3d4e5f6')
    _mark(temp_db, 'example-local', 'b1c2d3e4f5a6', removes_row=True)
    assert temp_db.list_deletion_ready_episodes() == [('example-local', 'b1c2d3e4f5a6')]

    temp_db.mark_episodes_for_deletion('example-local', ['b1c2d3e4f5a6'])
    assert _intent(temp_db, 'example-local', 'b1c2d3e4f5a6') == 1
    temp_db.clear_episode_deletion_requests('example-local', ['b1c2d3e4f5a6'], soft_only=True)
    assert _intent(temp_db, 'example-local', 'b1c2d3e4f5a6') == 1
    temp_db.clear_episode_deletion_requests('example-local', ['b1c2d3e4f5a6'])
    assert _intent(temp_db, 'example-local', 'b1c2d3e4f5a6') is None
    assert temp_db.get_episode('example-local', 'b1c2d3e4f5a6')['deletion_requested_at'] is None
    temp_db.mark_episodes_for_deletion('example-local', ['b1c2d3e4f5a6'])
    assert _intent(temp_db, 'example-local', 'b1c2d3e4f5a6') is None


def test_complete_and_sweep_ignore_a_soft_marked_local_episode(app_client):
    from api import get_database, get_storage
    from api.episode_delete import complete_requested_delete, sweep_requested_deletes
    db, storage = get_database(), get_storage()
    db.create_podcast('example-local', 'local://example-local', 'Local', feed_type='local')
    try:
        db.upsert_episode('example-local', 'a1b2c3d4e5f6', title='Ep', status='processed')
        db.mark_episodes_for_deletion('example-local', ['a1b2c3d4e5f6'])
        assert complete_requested_delete(db, storage, 'example-local', 'a1b2c3d4e5f6') is False
        assert sweep_requested_deletes(db, storage) == 0
        assert db.get_episode('example-local', 'a1b2c3d4e5f6') is not None
        db.mark_episodes_for_deletion('example-local', ['a1b2c3d4e5f6'], removes_row=True)
        assert complete_requested_delete(db, storage, 'example-local', 'a1b2c3d4e5f6') is True
        assert db.get_episode('example-local', 'a1b2c3d4e5f6') is None
    finally:
        db.delete_podcast('example-local')


def _age(db, slug, episode_id, stamp):
    db.get_connection().execute(
        "UPDATE episodes SET deletion_requested_at = ? WHERE episode_id = ? AND podcast_id = "
        "(SELECT id FROM podcasts WHERE slug = ?)", (stamp, episode_id, slug))
    db.get_connection().commit()


def test_stale_soft_marks_are_cleared_only_when_old_idle_and_soft(temp_db):
    from api.episode_delete import STALE_SOFT_MARK_SECONDS
    old = '2020-01-01T00:00:00Z'
    temp_db.create_podcast('example-local', 'local://example-local', 'Local', feed_type='local')
    for episode_id, removes_row in (('a1b2c3d4e5f6', False), ('b1c2d3e4f5a6', False),
                                    ('c1d2e3f4a5b6', False), ('d1e2f3a4b5c6', True)):
        _mark(temp_db, 'example-local', episode_id, removes_row=removes_row)
    for episode_id in ('a1b2c3d4e5f6', 'c1d2e3f4a5b6', 'd1e2f3a4b5c6'):
        _age(temp_db, 'example-local', episode_id, old)
    temp_db.get_connection().execute("DELETE FROM processing_runs")
    podcast_id = temp_db.get_podcast_by_slug('example-local')['id']
    temp_db.get_connection().execute(
        "INSERT INTO processing_runs (run_id, podcast_id, episode_id, state, owner_pid, started_at) "
        "VALUES ('run-1', ?, 'c1d2e3f4a5b6', 'running', 1, '2020-01-01T00:00:00Z')", (podcast_id,))
    temp_db.get_connection().commit()

    assert temp_db.clear_stale_soft_deletion_marks(STALE_SOFT_MARK_SECONDS) == 1

    def marked(episode_id):
        return temp_db.get_episode('example-local', episode_id)['deletion_requested_at'] is not None
    assert not marked('a1b2c3d4e5f6')
    assert marked('b1c2d3e4f5a6')
    assert marked('c1d2e3f4a5b6')
    assert marked('d1e2f3a4b5c6')
    assert temp_db.get_episode('example-local', 'a1b2c3d4e5f6') is not None
