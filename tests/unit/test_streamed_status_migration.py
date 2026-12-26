"""The 'streamed' episodes status CHECK rebuild keeps every row, column, index and trigger."""
import sqlite3

import pytest

from tests.conftest import _new_isolated_database

OLD_STATUSES = ['discovered', 'pending', 'processing', 'processed', 'failed',
                'permanently_failed', 'deferred']
GATE = 'episodes_status_streamed_v1'
FIXED = {'ad_detection_status': 'success', 'status': None}


def _schema(conn):
    return {
        'indexes': {r['name']: r['sql'] for r in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='episodes' "
            "AND name NOT LIKE 'sqlite_autoindex%'")},
        'triggers': {r['name']: r['sql'] for r in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='trigger'")},
    }


def _downgrade(conn, tail="'deferred')"):
    """Put the episodes table back at its pre-migration CHECK, as an existing install has it."""
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='episodes'").fetchone()[0]
    old_sql = sql.replace(",'streamed'", '').replace('CREATE TABLE IF NOT EXISTS episodes', 'CREATE TABLE episodes_old')
    old_sql = old_sql.replace('CREATE TABLE episodes ', 'CREATE TABLE episodes_old ')
    assert "'streamed'" not in old_sql
    old_sql = old_sql.replace("'deferred')", tail, 1)
    deps = conn.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND "
        "((type = 'index' AND tbl_name = 'episodes' AND name NOT LIKE 'sqlite_autoindex%') "
        "OR (type = 'trigger' AND sql LIKE '%episodes%'))").fetchall()
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    for dep in deps:
        if dep['type'] == 'trigger':
            conn.execute(f'DROP TRIGGER "{dep["name"]}"')
    conn.execute(old_sql)
    conn.execute("INSERT INTO episodes_old SELECT * FROM episodes")
    conn.execute("DROP TABLE episodes")
    conn.execute("ALTER TABLE episodes_old RENAME TO episodes")
    for dep in deps:
        conn.execute(dep['sql'])
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")


def _seed(conn):
    columns = list(conn.execute("PRAGMA table_info(episodes)"))
    conn.execute("INSERT INTO podcasts (slug, source_url, title) VALUES ('example-podcast', 'https://example.com/f.xml', 'Example')")
    podcast_id = conn.execute("SELECT id FROM podcasts WHERE slug='example-podcast'").fetchone()[0]
    for i, status in enumerate(OLD_STATUSES):
        values = {'podcast_id': podcast_id, 'episode_id': f'ep-{i}', 'original_url': f'https://example.com/{i}.mp3',
                  'status': status}
        for col in columns:
            name, kind = col['name'], (col['type'] or '').upper()
            if name in values or name == 'id':
                continue
            if name in FIXED:
                values[name] = FIXED[name]
            elif 'INT' in kind:
                values[name] = 3 + i
            elif kind in ('REAL', 'FLOAT') or 'REAL' in kind:
                values[name] = 2.5 + i
            elif name == 'tags':
                values[name] = '["a"]'
            else:
                values[name] = f'v-{name}-{i}'
        conn.execute(
            f"INSERT INTO episodes ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",  # noqa: S608
            list(values.values()))
    conn.commit()


def _rows(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM episodes ORDER BY id")]


@pytest.fixture
def old_db(temp_db):
    conn = temp_db.get_connection()
    _downgrade(conn)
    _seed(conn)
    assert "'streamed'" not in conn.execute("SELECT sql FROM sqlite_master WHERE name='episodes'").fetchone()[0]
    return temp_db


def test_the_rebuild_keeps_every_row_column_index_and_trigger(old_db):
    conn = old_db.get_connection()
    rows_before, schema_before = _rows(conn), _schema(conn)
    columns_before = [r['name'] for r in conn.execute("PRAGMA table_info(episodes)")]
    assert len(rows_before) == len(OLD_STATUSES)
    assert len(schema_before['indexes']) >= 20 and schema_before['triggers']

    old_db._add_streamed_episode_status(conn)

    assert _rows(conn) == rows_before
    assert [r['name'] for r in conn.execute("PRAGMA table_info(episodes)")] == columns_before
    assert _schema(conn) == schema_before
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_streamed_is_accepted_and_an_invalid_status_still_fails(old_db):
    conn = old_db.get_connection()
    old_db._add_streamed_episode_status(conn)
    podcast_id = conn.execute("SELECT id FROM podcasts").fetchone()[0]
    conn.execute("INSERT INTO episodes (podcast_id, episode_id, original_url, status) "
                 "VALUES (?, 'ep-streamed', 'https://example.com/s.mp3', 'streamed')", (podcast_id,))
    assert conn.execute("SELECT status FROM episodes WHERE episode_id = 'ep-streamed'").fetchone()[0] == 'streamed'
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO episodes (podcast_id, episode_id, original_url, status) "
                     "VALUES (?, 'ep-bad', 'https://example.com/b.mp3', 'bogus')", (podcast_id,))
    conn.rollback()


def test_running_the_migration_twice_changes_nothing(old_db):
    conn = old_db.get_connection()
    old_db._add_streamed_episode_status(conn)
    master = [tuple(r) for r in conn.execute("SELECT type, name, rootpage, sql FROM sqlite_master ORDER BY name")]
    rows = _rows(conn)

    old_db._add_streamed_episode_status(conn)
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (GATE,))
    conn.commit()
    old_db._add_streamed_episode_status(conn)

    assert [tuple(r) for r in conn.execute("SELECT type, name, rootpage, sql FROM sqlite_master ORDER BY name")] == master
    assert _rows(conn) == rows
    assert conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()[0] == 1


def test_a_fresh_database_already_allows_streamed(tmp_path):
    fresh = _new_isolated_database(str(tmp_path))
    conn = fresh.get_connection()
    assert "'streamed'" in conn.execute("SELECT sql FROM sqlite_master WHERE name='episodes'").fetchone()[0]
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()


def _master_state(conn):
    return ([tuple(r) for r in conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name")],
            _rows(conn))


@pytest.mark.parametrize('tail', ["'deferred' )", "'deferred'\n    )", "'deferred'  \n)"])
def test_a_status_check_with_other_spacing_is_rebuilt(temp_db, tail):
    conn = temp_db.get_connection()
    _downgrade(conn, tail)
    _seed(conn)
    rows_before = _rows(conn)
    temp_db._add_streamed_episode_status(conn)
    assert "'streamed'" in conn.execute("SELECT sql FROM sqlite_master WHERE name='episodes'").fetchone()[0]
    assert _rows(conn) == rows_before
    assert conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()


def test_an_unrecognised_status_check_raises_and_changes_nothing(temp_db):
    conn = temp_db.get_connection()
    _downgrade(conn)
    _seed(conn)
    conn.execute("PRAGMA writable_schema = ON")
    conn.execute("UPDATE sqlite_master SET sql = REPLACE(sql, 'CHECK(status IN', 'CHECK(status NOT IN') "
                 "WHERE name = 'episodes'")
    conn.execute("PRAGMA writable_schema = OFF")
    conn.commit()
    before = _master_state(conn)
    with pytest.raises(RuntimeError, match="expected CHECK"):
        temp_db._add_streamed_episode_status(conn)
    assert _master_state(conn) == before
    assert not conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()


def test_the_rebuild_never_reuses_a_deleted_id(old_db):
    conn = old_db.get_connection()
    highest = conn.execute("SELECT MAX(id) FROM episodes").fetchone()[0]
    conn.execute("DELETE FROM episodes WHERE id = ?", (highest,))
    conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'episodes'", (highest,))
    conn.commit()
    old_db._add_streamed_episode_status(conn)
    podcast_id = conn.execute("SELECT id FROM podcasts").fetchone()[0]
    cur = conn.execute("INSERT INTO episodes (podcast_id, episode_id, original_url) "
                       "VALUES (?, 'ep-new', 'https://example.com/n.mp3')", (podcast_id,))
    assert cur.lastrowid > highest


def test_a_failure_midway_leaves_the_original_table_and_no_gate(old_db):
    conn = old_db.get_connection()
    before = _master_state(conn)
    real_execute = conn.execute
    seen = []

    def failing(sql, *args):
        if isinstance(sql, str) and sql.lstrip().upper().startswith('CREATE INDEX'):
            seen.append(sql)
            if len(seen) == 3:
                raise sqlite3.OperationalError('injected failure')
        return real_execute(sql, *args)

    conn.execute = failing
    try:
        with pytest.raises(sqlite3.OperationalError, match='injected'):
            old_db._add_streamed_episode_status(conn)
    finally:
        del conn.execute
    assert len(seen) == 3
    assert _master_state(conn) == before
    assert not conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (GATE,)).fetchone()
    assert not conn.in_transaction
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
