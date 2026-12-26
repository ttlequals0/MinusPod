"""Stream history rows written before the history columns existed are backfilled once."""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

GATE = 'backfill_stream_history_columns_once'


def _row(db, podcast, episode_id, stats):
    row_id = db.record_processing_history(
        podcast_id=podcast['id'], podcast_slug=podcast['slug'], podcast_title=podcast['title'],
        episode_id=episode_id, episode_title='Episode', status='completed', ads_detected=1,
        processing_duration_seconds=5.0)
    conn = db.get_connection()
    conn.execute("UPDATE processing_history SET processing_stats_json = ? WHERE id = ?",
                 (json.dumps(stats) if stats is not None else None, row_id))
    conn.commit()
    return row_id


def _columns(db, row_id):
    return tuple(db.get_connection().execute(
        "SELECT is_stream, stream_outcome, stream_speed FROM processing_history WHERE id = ?",
        (row_id,)).fetchone())


def test_old_stream_rows_are_backfilled_and_other_rows_untouched(temp_db):
    temp_db.create_podcast('example-podcast', 'https://example.com/feed.xml', 'Example Podcast')
    podcast = temp_db.get_podcast_by_slug('example-podcast')
    old_stream = _row(temp_db, podcast, 'a1b2c3d4e5f6',
                      {'mode': 'stream', 'stream_outcome': 'complete', 'stream_speed': 2.5})
    normal = _row(temp_db, podcast, 'b1c2d3e4f5a6', {'mode': 'full', 'stream_speed': 9.0})
    no_stats = _row(temp_db, podcast, 'c1d2e3f4a5b6', None)
    conn = temp_db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.commit()

    temp_db._run_schema_migrations()

    assert _columns(temp_db, old_stream) == (1, 'complete', 2.5)
    assert _columns(temp_db, normal) == (0, None, None)
    assert _columns(temp_db, no_stats) == (0, None, None)
    totals = temp_db.get_processing_history_stats()
    assert totals['total_processed'] == 2


def test_the_backfill_is_a_noop_without_old_stream_rows_and_runs_once(temp_db):
    temp_db.create_podcast('example-podcast', 'https://example.com/feed.xml', 'Example Podcast')
    podcast = temp_db.get_podcast_by_slug('example-podcast')
    normal = _row(temp_db, podcast, 'b1c2d3e4f5a6', {'mode': 'full'})
    conn = temp_db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.commit()

    temp_db._run_schema_migrations()
    assert _columns(temp_db, normal) == (0, None, None)
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()[0] == 1

    late = _row(temp_db, podcast, 'a1b2c3d4e5f6', {'mode': 'stream'})
    temp_db._run_schema_migrations()
    assert _columns(temp_db, late)[0] == 0
