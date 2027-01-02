"""Session tables, indexes, triggers and the totals columns, for fresh and existing databases."""
import pytest

from database import Database
from database.listening import LISTENING_TABLES
from database.schema.tables import LISTENING_INDEX_SQL, LISTENING_TOTALS_TRIGGERS

NEW_TABLES = ('listening_sessions', 'listening_session_parts', 'listening_rollups',
              'listening_rolled_ids', 'listening_wraps')
TOTALS_COLUMNS = ('session_rows', 'counters_closed', 'stats_version')
SESSION_TRIGGERS = ('listening_totals_sessions_insert', 'listening_totals_sessions_delete')


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    yield Database(data_dir=str(tmp_path))
    Database._instance = None  # type: ignore[attr-defined]


def _names(conn, kind):
    return {r['name'] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = ?", (kind,))}


def _session(conn, profile_id, session_id, slug='example-podcast', episode_id='a1b2c3d4e5f6', parts=1):
    conn.execute(
        "INSERT INTO listening_sessions (profile_id, session_id, seq, device_id, slug, show_key, episode_id, "
        "started_at, wall_seconds, from_position, to_position) VALUES (?, ?, 1, 'dev', ?, 'key', ?, 1000, 10, 0, 10)",
        (profile_id, session_id, slug, episode_id))
    for part in range(parts):
        conn.execute(
            "INSERT INTO listening_session_parts (profile_id, session_id, part, day, hour, show_key, episode_id, "
            "listened_ms) VALUES (?, ?, ?, '2027-01-01', 0, 'key', ?, 5000)", (profile_id, session_id, part, episode_id))
    conn.commit()


def _totals(conn, profile_id):
    return conn.execute("SELECT * FROM listening_totals WHERE profile_id = ?", (profile_id,)).fetchone()


def _reopen(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    return Database(data_dir=str(tmp_path))


def test_fresh_database_has_the_session_tables_and_indexes(db):
    conn = db.get_connection()
    assert set(NEW_TABLES) <= _names(conn, 'table')
    for statement in LISTENING_INDEX_SQL:
        assert statement.split()[5] in _names(conn, 'index')
    assert set(SESSION_TRIGGERS) <= _names(conn, 'trigger')
    assert set(TOTALS_COLUMNS) <= {r['name'] for r in conn.execute("PRAGMA table_info(listening_totals)")}


def test_existing_database_gets_tables_columns_and_reseeds_without_reset(tmp_path):
    first = _reopen(tmp_path)
    conn = first.get_connection()
    pid = conn.execute("SELECT MIN(id) FROM profiles").fetchone()[0]
    conn.execute("INSERT INTO listening_statistics (profile_id, device_id, day, slug, seq) "
                 "VALUES (?, 'dev', '2026-01-01', 'example-podcast', 1)", (pid,))
    conn.commit()
    for trigger in SESSION_TRIGGERS:
        conn.execute(f"DROP TRIGGER {trigger}")
    for table in ('listening_session_parts', 'listening_sessions', 'listening_rollups',
                  'listening_rolled_ids', 'listening_wraps'):
        conn.execute(f"DROP TABLE {table}")
    for column in TOTALS_COLUMNS:
        conn.execute(f"ALTER TABLE listening_totals DROP COLUMN {column}")
    conn.commit()
    assert _totals(conn, pid)['stats_rows'] == 1

    conn = _reopen(tmp_path).get_connection()
    assert set(NEW_TABLES) <= _names(conn, 'table')
    assert set(SESSION_TRIGGERS) <= _names(conn, 'trigger')
    totals = _totals(conn, pid)
    assert totals['stats_rows'] == 1
    assert (totals['session_rows'], totals['counters_closed'], totals['stats_version']) == (0, 0, 0)

    _session(conn, pid, 's1')
    conn.execute("UPDATE listening_totals SET counters_closed = 1, stats_version = 5 WHERE profile_id = ?", (pid,))
    conn.execute(f"DROP TRIGGER {SESSION_TRIGGERS[0]}")
    conn.commit()
    conn = _reopen(tmp_path).get_connection()
    totals = _totals(conn, pid)
    assert (totals['session_rows'], totals['counters_closed'], totals['stats_version']) == (1, 1, 5)
    assert totals['stats_rows'] == 1
    assert SESSION_TRIGGERS[0] in _names(conn, 'trigger')


def test_session_rows_follow_inserts_and_deletes_and_cascade_removes_parts(db):
    conn = db.get_connection()
    pid = conn.execute("SELECT MIN(id) FROM profiles").fetchone()[0]
    _session(conn, pid, 's1', parts=2)
    _session(conn, pid, 's2')
    assert _totals(conn, pid)['session_rows'] == 2
    conn.execute("DELETE FROM listening_sessions WHERE session_id = 's1'")
    conn.commit()
    assert _totals(conn, pid)['session_rows'] == 1
    assert conn.execute("SELECT COUNT(*) FROM listening_session_parts WHERE session_id = 's1'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM listening_session_parts WHERE session_id = 's2'").fetchone()[0] == 1


def test_no_foreign_key_to_podcasts_or_episodes(db):
    conn = db.get_connection()
    pid = conn.execute("SELECT MIN(id) FROM profiles").fetchone()[0]
    podcast_id = db.create_podcast('example-podcast', 'https://example.com/feed.xml', 'Example')
    _session(conn, pid, 's1')
    conn.execute("DELETE FROM podcasts WHERE id = ?", (podcast_id,))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM listening_sessions").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM listening_session_parts").fetchone()[0] == 1
    for table in ('listening_sessions', 'listening_session_parts', 'listening_rollups',
                  'listening_rolled_ids', 'listening_wraps'):
        targets = {r['table'] for r in conn.execute(f"PRAGMA foreign_key_list({table})")}
        assert targets <= {'profiles', 'listening_sessions'}


def test_deleting_a_profile_removes_every_new_table_row(db):
    conn = db.get_connection()
    keep = conn.execute("SELECT MIN(id) FROM profiles").fetchone()[0]
    gone = db.create_profile('second-user', 'Second')['id']
    for pid in (keep, gone):
        _session(conn, pid, f's{pid}')
        conn.execute("INSERT INTO listening_rollups (profile_id, show_key, month) VALUES (?, 'key', '2026-12')", (pid,))
        conn.execute("INSERT INTO listening_rolled_ids (profile_id, session_id) VALUES (?, 'old')", (pid,))
        conn.execute("INSERT INTO listening_wraps (profile_id, year) VALUES (?, 2026)", (pid,))
    conn.commit()
    assert db.delete_profile(gone)
    for table in NEW_TABLES:
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE profile_id = ?", (gone,)).fetchone()[0] == 0  # noqa: S608
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE profile_id = ?", (keep,)).fetchone()[0] == 1  # noqa: S608
    assert set(NEW_TABLES) <= set(LISTENING_TABLES)
    assert list(LISTENING_TOTALS_TRIGGERS)[-2:] == list(SESSION_TRIGGERS)
