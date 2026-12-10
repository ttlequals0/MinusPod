"""pattern_corrections.audio_duration: written with each correction, backfilled once, read with confirms."""
from tests.unit.db_test_utils import _seed

GATE = 'pattern_corrections_audio_duration_backfill_once'


def _confirm(db, podcast_id, episode_id, duration=None):
    cid = db.create_pattern_correction(
        correction_type='confirm', episode_id=episode_id, podcast_id=podcast_id,
        original_bounds={'start': 100.0, 'end': 160.0})
    if duration is not None:
        db.get_connection().execute(
            "UPDATE pattern_corrections SET audio_duration = ? WHERE id = ?", (duration, cid))
        db.get_connection().commit()
    return cid


def _duration(db, cid):
    return db.get_connection().execute(
        "SELECT audio_duration FROM pattern_corrections WHERE id = ?", (cid,)).fetchone()[0]


def test_writer_stores_the_episode_original_duration(temp_db):
    podcast_id, eid = _seed(temp_db)
    cid = _confirm(temp_db, podcast_id, eid)
    assert _duration(temp_db, cid) == 3600.0
    assert temp_db.get_confirmed_corrections(podcast_id, eid)[0]['audio_duration'] == 3600.0


def test_writer_leaves_duration_null_without_an_episode_duration(temp_db):
    podcast_id, eid = _seed(temp_db)
    temp_db.get_connection().execute("UPDATE episodes SET original_duration = NULL")
    cid = _confirm(temp_db, podcast_id, eid)
    assert _duration(temp_db, cid) is None


def test_backfill_fills_null_rows_and_leaves_others(temp_db):
    podcast_id, eid = _seed(temp_db)
    null_row = _confirm(temp_db, podcast_id, eid)
    temp_db.get_connection().execute("UPDATE pattern_corrections SET audio_duration = NULL")
    stamped = _confirm(temp_db, podcast_id, eid, duration=1234.5)
    orphan = temp_db.create_pattern_correction(
        correction_type='confirm', episode_id='ffffffffffff', podcast_id=podcast_id,
        original_bounds={'start': 1.0, 'end': 2.0})
    no_podcast = temp_db.create_pattern_correction(
        correction_type='confirm', episode_id=eid, original_bounds={'start': 1.0, 'end': 2.0})
    conn = temp_db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.commit()
    before = conn.execute("SELECT COUNT(*) FROM pattern_corrections").fetchone()[0]

    temp_db._backfill_correction_audio_duration(conn)

    assert _duration(temp_db, null_row) == 3600.0
    assert _duration(temp_db, stamped) == 1234.5
    assert _duration(temp_db, orphan) is None
    assert _duration(temp_db, no_podcast) is None
    assert conn.execute("SELECT COUNT(*) FROM pattern_corrections").fetchone()[0] == before
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()
