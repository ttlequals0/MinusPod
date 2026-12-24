"""Old deletion marks are cleared once on upgrade so the auto-finish sweep deletes nothing."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

GATE = 'clear_stale_episode_deletion_marks_once'


def _mark(db, slug, episode_id):
    db.upsert_episode(slug, episode_id, title='Ep', status='processed')
    db.mark_episodes_for_deletion(slug, [episode_id])
    assert db.get_episode(slug, episode_id)['deletion_requested_at']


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
    assert temp_db.list_deletion_ready_episodes() == []

    _mark(temp_db, 'example-local', 'c1d2e3f4a5b6')
    temp_db._run_schema_migrations()
    assert temp_db.get_episode('example-local', 'c1d2e3f4a5b6')['deletion_requested_at']
